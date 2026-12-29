# blog-pipeline

Automated blog content pipeline: web scraping → Gemini AI writing → Blogger API publishing.

## Scripts

| Script | Description |
|--------|-------------|
| `blog_pipeline.py` | Full end-to-end pipeline: scrape source articles, generate draft with Gemini AI, publish to Blogger via Google API |
| `topic_research_workflow.py` | Research and rank potential blog topics by fetching and scoring content from multiple web sources |

## Prerequisites

- Python 3.9+
- Google Cloud project with **Blogger API v3** enabled
- OAuth 2.0 credentials (`credentials.json`) — stored outside the repo
- Gemini API key

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env   # fill in GEMINI_API_KEY and BLOGGER_BLOG_ID
```

Place your `credentials.json` (Google OAuth) in the project root (it is in `.gitignore`).

## Usage

```bash
# Gather sources on a topic (needs WEBSHARE_PROXY_URL)
python topic_research_workflow.py "python automation"

# Run the full pipeline (scrape, write, publish)
python blog_pipeline.py --keyword "best python libraries 2025"
```

## Notes

- First run will open a browser for Google OAuth authentication. Token is cached locally.
- Gemini AI generates draft articles — always review before publishing.
- Rate limits: Blogger API has a 10,000 request/day quota on free tier.

## Built with

Python · Gemini API · Google Blogger API · BeautifulSoup  
AI-assisted development (Claude, GitHub Copilot) — architecture, requirements, QA validation and debugging by me.
