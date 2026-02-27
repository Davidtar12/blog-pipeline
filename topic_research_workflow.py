"""Topic research workflow with mandatory Webshare proxy + I: drive storage.

Pipeline for a supplied topic:

1. Query Google for the top N results (default: 4) through the required
    Webshare proxy, then merge the visible paragraphs from each page.
2. Query YouTube (default: 5 videos) using the shared youtube_transcript_merger
    search helper so yt_dlp also respects the proxy.
3. For each video, reuse youtube_transcript_merger to pull captions or run the
    CUDA Whisper fallback (handled inside that module).
4. Append Google summaries and YouTube transcripts, then save the report under
    `I:\topic_research_outputs`.

Dependencies
------------
requests, beautifulsoup4, yt-dlp, youtube-transcript-api, whisper (for the
caption fallback inside youtube_transcript_merger) and torch with CUDA.

Usage
-----
python topic_research_workflow.py "Regulation of AI chips"
# or edit the TOPIC constant below, or leave blank to be prompted interactively.
"""
from __future__ import annotations

import logging
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import requests
from bs4 import BeautifulSoup

from youtube_transcript_merger import TranscriptResult, process_video, search_youtube

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
WEBSHARE_PROXY_URL = os.getenv("WEBSHARE_PROXY_URL")
if not WEBSHARE_PROXY_URL:
    raise SystemExit("Set WEBSHARE_PROXY_URL before running topic_research_workflow.")

I_DRIVE_ROOT = Path("I:/")
if not I_DRIVE_ROOT.exists():
    raise SystemExit("Drive I: is required for output storage.")

TOPIC = "REPLACE WITH YOUR TOPIC"
GOOGLE_RESULT_COUNT = 4
YOUTUBE_RESULT_COUNT = 5
OUTPUT_DIR = I_DRIVE_ROOT / "topic_research_outputs"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
MIN_PARAGRAPH_LENGTH = 40

PROXIES = {"http": WEBSHARE_PROXY_URL, "https": WEBSHARE_PROXY_URL}
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
}


@dataclass
class Article:
    title: str
    url: str
    snippet: str
    text: str


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "topic"


def _requests_kwargs(**overrides) -> Dict:
    kwargs: Dict = {"headers": HEADERS.copy(), "timeout": 30}
    kwargs["proxies"] = PROXIES
    kwargs.update(overrides)
    return kwargs


def resolve_topic(topic_arg: Optional[str]) -> str:
    topic = topic_arg or TOPIC
    if not topic or topic.upper().startswith("REPLACE"):
        topic = input("Enter research topic: ").strip()
    if not topic:
        raise SystemExit("A topic is required to run the workflow.")
    return topic


def normalize_google_link(href: Optional[str]) -> Optional[str]:
    if not href:
        return None
    if href.startswith("/url?"):
        from urllib.parse import parse_qs, urlparse

        parsed = urlparse("https://www.google.com" + href)
        target = parse_qs(parsed.query).get("q", [None])[0]
        return target
    if href.startswith("http"):
        return href
    return None


def search_google(topic: str, limit: int) -> List[Dict[str, str]]:
    params = {"q": topic, "num": limit, "hl": "en"}
    try:
        resp = requests.get("https://www.google.com/search", **_requests_kwargs(params=params))
        resp.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        logger.error("Google search failed: %s", exc)
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    results: List[Dict[str, str]] = []
    for block in soup.select("div.g"):
        link_tag = block.find("a")
        title_tag = block.find("h3")
        if not link_tag or not title_tag:
            continue
        url = normalize_google_link(link_tag.get("href"))
        if not url:
            continue
        snippet_tag = block.select_one(".VwiC3b")
        results.append(
            {
                "title": title_tag.get_text(strip=True),
                "url": url,
                "snippet": snippet_tag.get_text(" ", strip=True) if snippet_tag else "",
            }
        )
        if len(results) >= limit:
            break
    return results


def extract_article_text(url: str) -> Optional[str]:
    try:
        resp = requests.get(url, **_requests_kwargs())
        resp.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to download %s: %s", url, exc)
        return None

    soup = BeautifulSoup(resp.text, "html.parser")
    for tag in soup(["script", "style", "noscript", "header", "footer", "form"]):
        tag.decompose()

    paragraphs = []
    for paragraph in soup.find_all("p"):
        text = paragraph.get_text(" ", strip=True)
        if len(text) >= MIN_PARAGRAPH_LENGTH:
            paragraphs.append(text)

    combined = "\n".join(paragraphs).strip()
    return combined or None


def gather_google_articles(topic: str, limit: int) -> List[Article]:
    articles: List[Article] = []
    for result in search_google(topic, limit):
        body = extract_article_text(result["url"])
        if not body:
            continue
        articles.append(Article(title=result["title"], url=result["url"], snippet=result["snippet"], text=body))
    return articles


def gather_youtube_transcripts(urls: List[str]) -> List[TranscriptResult]:
    transcripts: List[TranscriptResult] = []
    for url in urls:
        logger.info("Transcribing %s", url)
        result = process_video(url)
        if result:
            transcripts.append(result)
    return transcripts


def render_articles_section(articles: List[Article]) -> str:
    if not articles:
        return "No Google articles were retrieved."
    parts = []
    for idx, article in enumerate(articles, start=1):
        parts.append(f"### Article {idx}: {article.title}\n{article.url}")
        if article.snippet:
            parts.append(f"Snippet: {article.snippet}\n")
        parts.append(article.text)
        parts.append("")
    return "\n".join(parts).strip()


def render_youtube_section(transcripts: List[TranscriptResult]) -> str:
    if not transcripts:
        return "No YouTube transcripts were generated."
    parts = []
    for idx, transcript in enumerate(transcripts, start=1):
        parts.append(f"### Video {idx}: {transcript.title}\n{transcript.url}\nSource: {transcript.source}\n")
        parts.append(transcript.text.strip())
        parts.append("")
    return "\n".join(parts).strip()


def build_report(topic: str, articles: List[Article], transcripts: List[TranscriptResult]) -> str:
    return "\n\n".join(
        [
            f"# Research Packet: {topic}",
            "## Web Articles",
            render_articles_section(articles),
            "",
            "## YouTube Transcripts",
            render_youtube_section(transcripts),
        ]
    ).strip()


def save_report(topic: str, content: str) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{slugify(topic)}_research.txt"
    output_path = OUTPUT_DIR / filename
    output_path.write_text(content, encoding="utf-8")
    logger.info("Saved consolidated report to %s", output_path)
    return output_path


def main(topic: Optional[str] = None) -> Path:
    topic = resolve_topic(topic)

    logger.info("Topic: %s", topic)
    articles = gather_google_articles(topic, GOOGLE_RESULT_COUNT)
    if not articles:
        logger.warning("No Google articles collected. The final report may be sparse.")

    youtube_urls = search_youtube(topic, YOUTUBE_RESULT_COUNT)
    transcripts = gather_youtube_transcripts(youtube_urls)

    report_text = build_report(topic, articles, transcripts)
    return save_report(topic, report_text)


if __name__ == "__main__":
    cli_topic = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else None
    main(cli_topic)
