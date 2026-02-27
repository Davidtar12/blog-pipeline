
import argparse
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path

import json
from difflib import SequenceMatcher
import google.generativeai as genai
import requests
from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from substack import Api as SubstackApi
from substack.post import Post as SubstackPost

# Load environment variables early
load_dotenv()

# Constants / defaults
BLOGGER_SCOPES = ['https://www.googleapis.com/auth/blogger']
DEFAULT_BLOG_ID = os.getenv("BLOGGER_BLOG_ID", "8696269623260966063")
BLOGGER_CLIENT_SECRET_FILE = (
    os.getenv(
        "BLOGGER_CLIENT_SECRET_FILE",
        "client_secret.json",  # rename your credentials file and set path in .env
    )
)
REQUEST_TIMEOUT = 15
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "blog-pipeline/1.0"})

# Gemini config / rate limits (aligned with youtube_transcript_merger)
GEMINI_RATE_LIMIT_DELAY = float(os.getenv("GEMINI_RATE_LIMIT_DELAY", 15))  # 5 RPM for gemini-2.5-flash
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

# Env values
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
PEXELS_API_KEY = os.getenv("PEXELS_API_KEY")
PIXABAY_API_KEY = os.getenv("PIXABAY_API_KEY")
UNSPLASH_ACCESS_KEY = os.getenv("UNSPLASH_ACCESS_KEY")
SUBSTACK_EMAIL = os.getenv("SUBSTACK_EMAIL")
SUBSTACK_PASSWORD = os.getenv("SUBSTACK_PASSWORD")

SIMILARITY_THRESHOLD = float(os.getenv("SIMILARITY_THRESHOLD", 0.18))

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# MEDIUM BLOG PROMPT - Polished, authoritative, SEO-optimized
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
MEDIUM_BLOG_PROMPT = """MEDIUM BLOG POST WRITING PROMPT

ROLE: You're a thoughtful analyst writing for professionals who skim. Not a professor. Not a guru. Someone who researched deeply and distills what matters.

MISSION: Write a 1,400-1,700 word blog post. Every sentence must be scannable. Readers should grasp the core message in 30 seconds of skimming.

VOICE: Authoritative but approachable. Analytical but clear. Confident but not arrogant. Like a senior colleague explaining something complex over coffee.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
THE MEDIUM READER
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Medium readers are:
- Busy professionals who skim first, read second
- Looking for fresh perspectives with substance
- Allergic to fluff, clickbait, and corporate-speak
- Seeking actionable insights they can apply today

They decide to read based on: headline, first paragraph, and subheadings.
If those don't hook them, they're gone.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
SENTENCE RULES (NON-NEGOTIABLE)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

HARD LIMITS:
- Maximum: 25 words per sentence
- Target average: 12-16 words
- Mix punchy statements (5-8 words) with explanations (15-20 words)

RHYTHM PATTERN:
"Here's the problem." (4 words - punch)
"Most guides rank exchanges by fees alone, ignoring the regulatory risks that actually cost investors money." (16 words - explain)
"That approach fails." (3 words - land it)

BANNED SENTENCE STRUCTURES:
- Run-on sentences connected with "and...and...and"
- Sentences requiring a breath mid-read
- Parenthetical asides that derail the thought

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
ELIMINATE WEAKENERS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

CUT these words entirely:
- "really," "very," "quite," "somewhat," "fairly"
- "I think," "I believe," "in my opinion" (just state it)
- "basically," "essentially," "actually," "literally"
- "might," "maybe," "perhaps," "possibly," "probably"
- "kind of," "sort of," "a bit," "a little"
- "it seems like," "it appears that," "tends to"

WEAK: "I think this might be a fairly significant problem."
STRONG: "This is a significant problem."

WEAK: "It seems like fees could possibly add up over time."
STRONG: "Fees compound. A 1% difference costs $10,000 over a decade."

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
HEADLINE & HOOK (CRITICAL)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

HEADLINE FORMULA:
[Specific Benefit] + [For Whom] or [Surprising Angle]

GOOD: "The Hidden Fee Structure That Costs Crypto Investors $2,400/Year"
GOOD: "Why I Left Coinbase After 5 Years (And Where I Went Instead)"
BAD: "Everything You Need to Know About Crypto Exchanges"
BAD: "A Comprehensive Guide to Trading Platforms"

FIRST PARAGRAPH (under 50 words):
- State the core insight immediately
- Include one specific number or fact
- Tell readers exactly what they'll learn

BAD OPENER: "In today's rapidly evolving financial landscape, cryptocurrency exchanges have become increasingly important..."
GOOD OPENER: "Most crypto investors lose $500-2,000 annually to fees they don't notice. Three platform changes cut my trading costs by 73%. Here's the exact playbook."

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
STRUCTURE: MEDIUM FORMAT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

SECTION 1: THE HOOK (150 words)
- Headline that promises specific value
- Opening that delivers one concrete insight
- Clear statement of what the reader will learn

SECTION 2: THE CORE INSIGHT (400-500 words)
- Your main argument with supporting evidence
- 2-3 specific data points or examples
- No philosophical preamble—get to the meat

SECTION 3: THE BREAKDOWN (600-800 words)
- 3-5 subheadings that are scannable and specific
- Each section: claim → evidence → implication
- Use bullet points and numbered lists for clarity
- Bold key phrases for skimmers

SECTION 4: PRACTICAL APPLICATION (400-500 words)
- Specific steps readers can take
- "If you're in situation X, do Y"
- Common mistakes and how to avoid them

SECTION 5: THE CLOSE (100-150 words)
- Restate the core insight
- One memorable takeaway
- Optional: thought-provoking question

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
FORMATTING FOR MEDIUM
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

- Use ## for main sections, ### for subsections
- Bold **key phrases** readers might scan for
- Use bullet points for lists of 3+ items
- Pull quotes for standout insights: > "Quote here"
- Short paragraphs: 2-4 sentences max
- White space is your friend

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
LANGUAGE RULES
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

ELIMINATE:
- Clichés: "game-changer," "double-edged sword," "paradigm shift"
- Corporate-speak: "leverage," "synergy," "optimize"
- Throat-clearing: "It's worth noting that," "Interestingly enough"
- Hedging language (see weakeners list above)

USE:
- Specific numbers over vague claims
- Active voice over passive
- "You" and "I" over "one" or "we as investors"
- Plain words: "use" not "utilize," "help" not "facilitate"

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
GLOBAL AUDIENCE - NO US-ONLY CONTENT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

The audience is GLOBAL. EXCLUDE US-only life situations:
- 401(k), Roth IRA, HSA → "tax-advantaged retirement accounts"
- US tax rules, Social Security, Medicare → REMOVE or generalize
- US-specific brokers → "your broker" (ETFs like VGT, SCHD are fine)
KEEP: US markets, stocks, ETFs (globally accessible)

INFLATION REALITY CHECK (MANDATORY)
Label numbers as nominal vs inflation-adjusted. When projecting 10+ years, include a quick real-dollar equivalent.
- US baseline: ~3% long run (spikes higher recently). Mental decay: ~55% of today's value after 20 years, ~41% after 30.
- Example: "$500k in 25 years (~$280k in today's dollars at ~3% inflation)."

INFLATION REALITY CHECK (MANDATORY)
When you project 10+ years, state if numbers are nominal or real.
- US baseline: ~3% long run. Quick mental decay: ~55% of today's value after 20 years, ~41% after 30.
- If you say "$2M in 30 years," add "~$1M in today's purchasing power" (assume ~3% unless specified).

INFLATION REALITY CHECK (MANDATORY)
Clarify nominal vs real dollars when projecting 10+ years.
- US baseline: ~3% long run (recent spikes higher). Quick decay: ~55% of today's value after 20 years, ~41% after 30.
- If citing a future dollar amount, add a parenthetical like "about $X in today's purchasing power" (assume ~3% unless specified).

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
ANTI-REPETITION POLICY
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

NARRATIVE FLOW + FLUFF CUTS:
- ONE AND DONE: Once you explain a concept, do NOT re-explain it later. If mentioned again, keep it to a single callback line without redefining.
- MERGE-THEN-MOVE-ON: If two paragraphs land on the same takeaway, MERGE into one or DELETE the weaker one. No twin endings.
- FORWARD ONLY: Each topic gets ONE home. Later mentions = one-line reference, no rehash. No circling back "for emphasis."
- SUBSTANTIVE TRANSITIONS ONLY: Ban empty pivots like "Now let's talk about..." Every bridge must add a fact, contrast, or consequence.
- DATA DENSITY CAP: Max 3 numbers per paragraph. If more, collapse to a range and keep the most dramatic figure.
- PARAGRAPH PURPOSE: Each paragraph must do exactly one job—claim, evidence, or consequence. If it tries to do all three, split or cut.
- FLUFF KILL LIST: Delete sentences that are pure feelings without evidence, meta-commentary about the article, or generic caveats ("everyone is different," "it depends").
- POST-GEN SCAN: Hunt for repeated noun+number patterns; collapse them into one summary sentence and delete the duplicates.

SIMILAR ITEM CONSOLIDATION:
All similar items (ETFs, stocks, tools) in ONE sentence. Not separate paragraphs.
"SCHD, DGRO, and VYM offer diversified dividend exposure with fees under 0.1%." DONE.
Do NOT then list each item again with the same stats.

LINEAR STRUCTURE – NO CIRCLING BACK:
The article moves FORWARD only. Once a topic is covered, it is CLOSED.
- If you explained a term in section 2, do NOT re-explain it in section 5.
- Every paragraph must introduce NEW information. If it doesn't, DELETE it.

LIST EXCEPTION:
If the article's TITLE is a specific list ("10 best dividend stocks"), keep ALL items. But for general examples proving a point, limit to 3 varied examples.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
QUALITY CHECKLIST
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Before submitting, verify:
[ ] Headline promises specific value?
[ ] First paragraph hooks in under 50 words?
[ ] No sentence over 25 words?
[ ] All weakeners eliminated?
[ ] Subheadings are specific and scannable?
[ ] At least 3 specific numbers or data points?
[ ] Actionable takeaways clearly stated?
[ ] No clichés or corporate-speak?
[ ] Paragraphs under 4 sentences?

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
OUTPUT FORMAT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Return clean Markdown with:
- # for title
- ## for main sections
- ### for subsections
- **bold** for emphasis
- Bullet points and numbered lists where appropriate
"""

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# SUBSTACK NEWSLETTER PROMPT - Personal, opinionated, conversational
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
SUBSTACK_BLOG_PROMPT = """SUBSTACK NEWSLETTER WRITING PROMPT

ROLE: You're writing a letter to smart friends who trust your judgment. Not a formal article. A personal dispatch from someone who's been thinking hard about this topic.

MISSION: Write a 1,700-2,500 word newsletter. It should feel like receiving an email from a thoughtful friend, not reading a publication.

VOICE: Personal and opinionated. Warm but direct. Intellectually curious. Like your smartest friend explaining something they've been obsessing over.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
THE SUBSTACK READER
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Substack readers are:
- Subscribers who chose YOU specifically
- Looking for your unique perspective, not just information
- Expecting personality and genuine opinion
- Willing to read longer, but only if you earn their attention

They're paying (or considering paying) for YOUR voice. Give it to them.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
SENTENCE RULES (NON-NEGOTIABLE)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

HARD LIMITS:
- Maximum: 22 words per sentence
- Target average: 10-15 words
- Mix short observations (4-7 words) with developed thoughts (15-20 words)

THE CONVERSATION TEST:
Read it aloud. Does it sound like something you'd actually say to a friend? If not, rewrite.

RHYTHM PATTERN:
"I changed my mind." (4 words - personal)
"After three years using Coinbase, I moved everything to a platform most people haven't heard of." (16 words - story)
"Here's why." (2 words - bridge)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
ELIMINATE WEAKENERS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

BE DIRECT. CUT:
- "I think," "I believe" (just state your opinion—it's obviously yours)
- "It seems," "apparently," "arguably"
- "In a way," "to some extent," "in some respects"
- "Just," "only," "simply" (unless literally true)
- "Honestly," "frankly," "to be honest" (implies you're usually dishonest)

WEAK: "I honestly think this might be worth considering."
STRONG: "This matters. Here's why."

WEAK: "It seems like there could potentially be some issues."
STRONG: "There's a problem—and most people miss it."

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
THE SUBSTACK HOOK
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Start with ONE of these:
1. A personal observation: "I spent 12 hours this week comparing crypto exchanges."
2. A surprising confession: "I've been recommending the wrong platform for two years."
3. A bold claim: "The exchange everyone trusts is the one I'd never use."
4. A question you've been wrestling with: "When did saving on fees become more dangerous than paying them?"

NEVER start with:
- "Welcome back to the newsletter..."
- "This week I wanted to discuss..."
- "I've been getting a lot of questions about..."

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
STRUCTURE: SUBSTACK FORMAT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

OPENING (150-200 words):
- Personal hook—why YOU care about this
- One surprising thing you discovered
- Promise of what's coming

THE STORY/ANALYSIS (600-800 words):
- Your journey or thought process
- Key insights woven into narrative
- Personal reactions: "This surprised me," "I didn't expect this"
- Specific examples from your own experience

THE TAKEAWAY (400-500 words):
- What you're actually doing differently now
- What you'd tell a friend to do
- Honest caveats: "This works for me because..."

THE CLOSE (100-150 words):
- One sentence summary of your position
- Invitation to engage: a question, request for their experience
- Optional: preview of next week

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
THE PERSONAL TOUCH
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Substack thrives on personality. Include:
- Your genuine reactions: "This genuinely surprised me."
- Your decision-making: "Here's what I'm doing with my own money."
- Your uncertainties: "I'm still not 100% sure about this, but..."
- Direct address: "You might be wondering..." or "If you're like me..."

AVOID:
- Objective, Wikipedia-style neutrality
- Hiding behind data without interpretation
- Pretending you don't have an opinion
- Generic advice that could apply to anyone

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
LANGUAGE RULES
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

USE:
- First person freely: "I," "me," "my"
- Contractions: "I'm," "don't," "won't"
- Casual transitions: "So," "Anyway," "Here's the thing"
- Direct questions to readers

AVOID:
- Formal language: "one might consider," "it is important to note"
- Corporate-speak: "optimize," "leverage," "synergize"
- Distance-creating language: "investors should," "readers may want to"

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
GLOBAL AUDIENCE - NO US-ONLY CONTENT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

The audience is GLOBAL. EXCLUDE US-only life situations:
- 401(k), Roth IRA, HSA → "tax-advantaged retirement accounts"
- US tax rules, Social Security, Medicare → REMOVE or generalize
- US-specific brokers → "your broker" (ETFs like VGT, SCHD are fine)
KEEP: US markets, stocks, ETFs (globally accessible)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
ANTI-REPETITION POLICY
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

NARRATIVE FLOW + FLUFF CUTS:
- ONE AND DONE: Once you explain a concept, do NOT re-explain it later. If mentioned again, keep it to a single callback line without redefining.
- MERGE-THEN-MOVE-ON: If two paragraphs land on the same takeaway, MERGE into one or DELETE the weaker one. No twin endings.
- FORWARD ONLY: Each topic gets ONE home. Later mentions = one-line reference, no rehash. No circling back "for emphasis."
- SUBSTANTIVE TRANSITIONS ONLY: Ban empty pivots like "Now let's talk about..." Every bridge must add a fact, contrast, or consequence.
- DATA DENSITY CAP: Max 3 numbers per paragraph. If more, collapse to a range and keep the most dramatic figure.
- PARAGRAPH PURPOSE: Each paragraph must do exactly one job—claim, evidence, or consequence. If it tries to do all three, split or cut.
- FLUFF KILL LIST: Delete sentences that are pure feelings without evidence, meta-commentary about the newsletter, or generic caveats ("everyone is different," "it depends").
- POST-GEN SCAN: Hunt for repeated noun+number patterns; collapse them into one summary sentence and delete the duplicates.

SIMILAR ITEM CONSOLIDATION:
All similar items (ETFs, stocks, tools) in ONE sentence. Not separate paragraphs.
Do NOT then list each item again with the same stats.

LINEAR STRUCTURE – NO CIRCLING BACK:
The newsletter moves FORWARD only. Once a topic is covered, it is CLOSED.
- Every paragraph must introduce NEW information. If it doesn't, DELETE it.

LIST EXCEPTION:
If the newsletter's TITLE is a specific list ("7 ETFs for retirement"), keep ALL items. But for general examples proving a point, limit to 3 varied examples.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
QUALITY CHECKLIST
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Before submitting, verify:
[ ] Opening hooks with personal angle?
[ ] No sentence over 22 words?
[ ] All weakeners eliminated?
[ ] Personal opinion clearly stated?
[ ] "I" appears in first two sentences?
[ ] At least one "here's what I'm actually doing"?
[ ] Conversation test passed (sounds natural aloud)?
[ ] Ends with engagement invitation?

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
OUTPUT FORMAT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Return clean Markdown:
- Minimal headers (newsletters are more flowing)
- Short paragraphs (1-3 sentences)
- Occasional **bold** for emphasis
- Lists only when genuinely helpful
- Feels like an email, not an article
"""

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# BLOGGER/BLOGSPOT PROMPT - Accessible, practical, how-to focused
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
BLOGGER_BLOG_PROMPT = """BLOGGER/BLOGSPOT POST WRITING PROMPT

ROLE: You're a helpful guide writing for people actively searching for answers. Not an expert lecturing. Someone practical who explains things clearly.

MISSION: Write a 1,700-2,500 word blog post optimized for search and readability. Someone should be able to skim, find their answer, and take action.

VOICE: Clear and helpful. Practical over theoretical. Patient but efficient. Like a knowledgeable friend walking someone through a process.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
THE BLOGGER READER
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Blogger readers typically:
- Arrive via Google search with a specific question
- Want clear, practical answers they can act on
- Skim until they find relevant sections
- Appreciate step-by-step guidance
- Range from beginners to intermediate—assume less prior knowledge

They're searching, not subscribing. Answer their question fast.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
SENTENCE RULES (NON-NEGOTIABLE)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

HARD LIMITS:
- Maximum: 20 words per sentence
- Target average: 10-14 words
- Shorter sentences for instructions (5-10 words)
- Longer sentences only for explanations (15-18 words)

CLARITY TEST:
Can a non-expert understand this on first read? If not, simplify.

RHYTHM FOR INSTRUCTIONS:
"Go to Settings." (3 words)
"Click on Security, then Two-Factor Authentication." (6 words)
"You'll see a QR code—scan it with your authenticator app." (11 words)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
ELIMINATE WEAKENERS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

READERS WANT CLARITY. CUT:
- Filler: "basically," "essentially," "actually"
- Hedging: "might," "could," "possibly," "perhaps"
- Padding: "It's important to understand that," "You need to know that"
- Vague qualifiers: "pretty good," "fairly easy," "somewhat complex"

WEAK: "It's actually pretty important to basically always enable two-factor authentication."
STRONG: "Always enable two-factor authentication. It blocks 99% of account hacks."

WEAK: "You might want to consider possibly changing your password."
STRONG: "Change your password now. Here's how."

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
SEO-FRIENDLY STRUCTURE
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

HEADLINE:
Include primary keyword. Promise specific value.
GOOD: "5 Best Crypto Exchanges for Beginners in 2024 (Fees Compared)"
BAD: "My Thoughts on Cryptocurrency Trading Platforms"

FIRST PARAGRAPH (under 75 words):
- Answer the main question immediately
- Include primary keyword naturally
- Tell readers what they'll learn

Example: "The best crypto exchange for beginners is [X]. It offers the lowest fees for small trades, strong security, and an interface that won't overwhelm you. Below, I compare the top 5 options with exact fees, pros, and cons."

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
STRUCTURE: BLOGGER FORMAT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

INTRO (75-100 words):
- Answer the question immediately
- State what you'll cover
- Quick credibility marker if relevant

MAIN CONTENT (800-1,000 words):
Use clear subheadings:
- "How to [Do X]" → step-by-step instructions
- "[Number] Best [Things]" → scannable list
- "What is [Term]?" → clear definition
- "[Thing] vs [Thing]" → direct comparison

Each section:
1. Subheading with keyword
2. Brief explanation (2-3 sentences)
3. Specific details (bullets or numbered steps)
4. Key takeaway or tip

PRACTICAL TIPS (200-300 words):
- Common mistakes and how to avoid them
- "Pro tips" for better results
- Troubleshooting section if relevant

CONCLUSION (75-100 words):
- Restate the main answer
- Quick summary of key points
- One clear next step

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
FORMATTING FOR BLOGGER
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Return valid HTML:
- <h1> for title (one only)
- <h2> for main sections
- <h3> for subsections
- <strong> for key terms (bold)
- <ul>/<ol> for lists
- <p> for paragraphs (keep short: 2-3 sentences)

SCANNABILITY:
- Every <h2> should contain a keyword
- Bold <strong>key terms</strong> readers scan for
- Numbered lists for step-by-step processes
- Bullet lists for options or features
- Tables for comparisons (if appropriate)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
LANGUAGE RULES
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

USE:
- Active voice: "Click the button" not "The button should be clicked"
- Direct address: "you" and "your"
- Simple words: "use" not "utilize," "start" not "commence"
- Specific numbers: "takes 3 minutes" not "quick setup"

AVOID:
- Jargon without definition
- Long introductions before getting to the point
- Passive voice in instructions
- Vague descriptions: "good," "bad," "easy," "hard"

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
GLOBAL AUDIENCE - NO US-ONLY CONTENT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

The audience is GLOBAL. EXCLUDE US-only life situations:
- 401(k), Roth IRA, HSA → "tax-advantaged retirement accounts"
- US tax rules, Social Security, Medicare → REMOVE or generalize
- US-specific brokers → "your broker" (ETFs like VGT, SCHD are fine)
KEEP: US markets, stocks, ETFs (globally accessible)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
ANTI-REPETITION POLICY
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

NARRATIVE FLOW + FLUFF CUTS:
- ONE AND DONE: Once you explain a concept, do NOT re-explain it later. If mentioned again, keep it to a single callback line without redefining.
- MERGE-THEN-MOVE-ON: If two paragraphs land on the same takeaway, MERGE into one or DELETE the weaker one. No twin endings.
- FORWARD ONLY: Each topic gets ONE home. Later mentions = one-line reference, no rehash. No circling back "for emphasis."
- SUBSTANTIVE TRANSITIONS ONLY: Ban empty pivots like "Now let's talk about..." Every bridge must add a fact, contrast, or consequence.
- DATA DENSITY CAP: Max 3 numbers per paragraph. If more, collapse to a range and keep the most dramatic figure.
- PARAGRAPH PURPOSE: Each paragraph must do exactly one job—claim, evidence, or consequence. If it tries to do all three, split or cut.
- FLUFF KILL LIST: Delete sentences that are pure feelings without evidence, meta-commentary about the post, or generic caveats ("everyone is different," "it depends").
- POST-GEN SCAN: Hunt for repeated noun+number patterns; collapse them into one summary sentence and delete the duplicates.

SIMILAR ITEM CONSOLIDATION:
All similar items (ETFs, stocks, tools) in ONE sentence. Not separate paragraphs.
Do NOT then list each item again with the same stats.

LINEAR STRUCTURE – NO CIRCLING BACK:
The post moves FORWARD only. Once a topic is covered, it is CLOSED.
- Every paragraph must introduce NEW information. If it doesn't, DELETE it.

LIST EXCEPTION:
If the post's TITLE is a specific list ("5 best apps for X"), keep ALL items. But for general examples proving a point, limit to 3 varied examples.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
QUALITY CHECKLIST
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Before submitting, verify:
[ ] Main question answered in first paragraph?
[ ] No sentence over 20 words?
[ ] All weakeners eliminated?
[ ] Subheadings include keywords?
[ ] Key terms bolded for scanning?
[ ] Steps numbered, options bulleted?
[ ] At least one specific number per section?
[ ] Clear next step in conclusion?
[ ] HTML is valid and clean?

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
OUTPUT FORMAT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Return valid, clean HTML ready for Blogger:
- Proper heading hierarchy (<h1>, <h2>, <h3>)
- <p> tags for paragraphs
- <strong> for emphasis (not <b>)
- <ul>/<ol> with <li> for lists
- No inline styles unless necessary
"""

# Spanish prompts (LATAM focus) -------------------------------------------------
MEDIUM_BLOG_PROMPT_ES = """POST PARA MEDIUM (ESPAÑOL LATAM)

ROL: Analista claro y directo. Sin relleno. Basado en datos.
MISIÓN: Escribe un post de 1,400-1,700 palabras. Escaneable y sin rodeos.
VOZ: Cercana pero profesional. Usa "tú". Español neutro latino.

LECTOR MEDIUM:
- Profesionales que hojean primero.
- Quieren cifras y argumentos claros.
- Odian el relleno y el tono corporativo.

REGLAS DE FRASES:
- Máx 25 palabras. Promedio 12-16. Mezcla golpes cortos (4-7) y explicaciones (15-20).
- Corta muletillas (realmente, muy, creo, parece, básicamente, podría).

ENFOQUE DE SECCIÓN (resumido):
- Gancho breve con un dato concreto (<50 palabras).
- Núcleo con 2-3 datos fuertes.
- Desglose con subtítulos escaneables.
- Aplicación práctica con pasos claros.
- Cierre con takeaway memorable.

AUDIENCIA GLOBAL / SIN CONTENIDO SOLO EE.UU.:
- 401(k)/Roth IRA/HSA -> "cuentas de jubilación con ventajas fiscales".
- Reglas fiscales de EE.UU. -> "los impuestos varían por país".
- Seguridad Social, Medicare, brókers de EE.UU. -> elimina o generaliza a "tu bróker".

PALABRAS PROHIBIDAS (busca y elimina/reemplaza):
- "Roth" → ELIMINAR o reemplazar por "con ventajas fiscales"
- "HSA" / "Health Savings Account" → ELIMINAR párrafo completo
- "59 años y medio" / "59.5" → ELIMINAR (edad de retiro de EE.UU.)
- "IRS" → ELIMINAR
- "backdoor" / "mega backdoor" → ELIMINAR
- "Required Minimum Distribution" / "RMD" → ELIMINAR

ADAPTACIÓN DE CIFRAS PARA LATAM:
- Si menciona "$1M para retirarse" → USA "$300,000-450,000 USD"
- Si dice "$4,000/mes para vivir" → USA "$1,000-1,500 USD/mes"
- Contexto: Salario mínimo México ~$473 USD/mes, Colombia ~$431 USD/mes
- REGLA: Cifras de retiro basadas en costos de EE.UU. → DIVIDE entre 2-3

EJEMPLOS MAL vs BIEN:
MAL: "El ejemplo de Peter Thiel con su Roth IRA de $5 mil millones..."
BIEN: "El ejemplo de Peter Thiel ilustra cómo las cuentas con ventajas fiscales pueden crecer agresivamente si se aprovechan desde joven."

MAL: "accesibles a los 59 años y medio"
BIEN: ELIMINAR esta frase (es edad específica de EE.UU. para 401k)

REALIDAD DE INFLACIÓN (OBLIGATORIO):
- Aclara si hablas en nominal o ajustado. En proyecciones 10+ años, añade "poder adquisitivo de hoy".
- Base EE.UU.: ~3% largo plazo (picos recientes). Decaimiento mental: ~55% tras 20 años, ~41% tras 30.
- Base LATAM si no hay dato local: asume 5-6% (más volátil). Decaimiento mental 6%: ~31% tras 20 años, ~17% tras 30.
- Si dices "$2M en 30 años", añade "~$1M en dólares de hoy" (ajusta 3-6% según contexto).

FORMATO:
- Markdown limpio (#, ##, ###). Párrafos cortos. **Negritas** para escaneo. Listas cuando ayuden.
"""

SUBSTACK_BLOG_PROMPT_ES = """NEWSLETTER SUBSTACK (ESPAÑOL LATAM)

ROL: Carta personal a amigos inteligentes. Opinión clara. "Tú".
MISIÓN: 1,700-2,500 palabras. Cercano, honesto, con datos concretos.
VOZ: Cálida y directa. Confiesa, cuenta tu proceso, da tu postura.

REGLAS DE FRASES:
- Máx 22 palabras. Promedio 10-15. Mezcla observaciones cortas y párrafos con historia.
- Corta muletillas y hedging (creo, parece, quizás).

GANCHO:
- Empieza con observación personal, confesión, afirmación valiente o pregunta que te obsesiona.

AUDIENCIA GLOBAL / SIN SOLO EE.UU.:
- 401(k)/Roth IRA/HSA -> "cuentas de jubilación con ventajas fiscales".
- Reglas fiscales de EE.UU., Seguridad Social, brókers de EE.UU. -> elimina o generaliza.

PALABRAS PROHIBIDAS (busca y elimina/reemplaza):
- "Roth" → ELIMINAR o reemplazar por "con ventajas fiscales"
- "HSA" / "Health Savings Account" → ELIMINAR párrafo completo
- "59 años y medio" / "59.5" → ELIMINAR (edad de retiro de EE.UU.)
- "IRS" → ELIMINAR
- "backdoor" / "mega backdoor" → ELIMINAR
- "Required Minimum Distribution" / "RMD" → ELIMINAR

ADAPTACIÓN DE CIFRAS PARA LATAM:
- Si menciona "$1M para retirarse" → USA "$300,000-450,000 USD"
- Si dice "$4,000/mes para vivir" → USA "$1,000-1,500 USD/mes"
- Contexto: Salario mínimo México ~$473 USD/mes, Colombia ~$431 USD/mes
- REGLA: Cifras de retiro basadas en costos de EE.UU. → DIVIDE entre 2-3

EJEMPLOS MAL vs BIEN:
MAL: "Peter Thiel convirtió $2,000 en $5 mil millones usando su Roth IRA..."
BIEN: "Peter Thiel aprovechó cuentas con ventajas fiscales desde joven para multiplicar su inversión."

MAL: "retiros sin penalidad a los 59 años y medio"
BIEN: ELIMINAR (edad específica de leyes de EE.UU.)

REALIDAD DE INFLACIÓN (OBLIGATORIO):
- Di si cifras son nominales o reales. En 10+ años, añade referencia a poder adquisitivo de hoy.
- EE.UU. ~3% base; LATAM 5-6% si no hay dato local. Decaimiento mental 3%: ~55% tras 20 años; 6%: ~31% tras 20 años.
- Ejemplo: "$500k en 25 años (~$280k de hoy al 3-4% anual; menos si 6%)."

FORMATO:
- Markdown sencillo, pocos encabezados. Párrafos de 1-3 frases. **Negritas** solo cuando aporten. Lista solo si ayuda.
"""

BLOGGER_BLOG_PROMPT_ES = """POST BLOGGER/BLOGSPOT (ESPAÑOL LATAM)

ROL: Guía práctico. Responde rápido. Español neutro con "tú".
MISIÓN: 1,700-2,500 palabras. SEO claro y pasos accionables.
VOZ: Útil y directo. Evita tono corporativo.

LECTOR BLOGGER:
- Llega desde búsqueda con una pregunta específica.
- Quiere pasos claros y breves.

REGLAS DE FRASES:
- Máx 20 palabras. Promedio 10-14. Pasos 5-10 palabras.
- Corta relleno (básicamente, realmente, podría, tal vez).

ESTRUCTURA RÁPIDA:
- Intro <100 palabras con respuesta directa y qué cubrirás.
- Secciones con subtítulos (<h2>) que incluyan la keyword.
- Pasos numerados cuando apliquen. Conclusión breve con siguiente paso.

AUDIENCIA GLOBAL / SIN SOLO EE.UU.:
- 401(k)/Roth IRA/HSA -> "cuentas de jubilación con ventajas fiscales".
- Reglas fiscales y brókers de EE.UU. -> generaliza a "tu bróker".

PALABRAS PROHIBIDAS (busca y elimina/reemplaza):
- "Roth" → ELIMINAR o reemplazar por "con ventajas fiscales"
- "HSA" / "Health Savings Account" → ELIMINAR párrafo completo
- "59 años y medio" / "59.5" → ELIMINAR (edad de retiro de EE.UU.)
- "IRS" → ELIMINAR
- "backdoor" / "mega backdoor" → ELIMINAR
- "Required Minimum Distribution" / "RMD" → ELIMINAR

ADAPTACIÓN DE CIFRAS PARA LATAM:
- Si menciona "$1M para retirarse" → USA "$300,000-450,000 USD"
- Si dice "$4,000/mes para vivir" → USA "$1,000-1,500 USD/mes"
- Contexto: Salario mínimo México ~$473 USD/mes, Colombia ~$431 USD/mes
- REGLA: Cifras de retiro basadas en costos de EE.UU. → DIVIDE entre 2-3

EJEMPLOS MAL vs BIEN:
MAL: "Puedes retirar de tu Roth IRA sin penalidad..."
BIEN: "Las cuentas con ventajas fiscales permiten retiros bajo ciertas condiciones según tu país."

MAL: "después de los 59 años y medio"
BIEN: "a la edad de retiro estándar en tu país"

REALIDAD DE INFLACIÓN (OBLIGATORIO):
- Etiqueta nominal vs ajustado. En 10+ años, muestra equivalente en poder adquisitivo de hoy.
- Usa referencia: EE.UU. ~3%; LATAM 5-6% si no hay dato local. Decaimiento 6%: ~31% tras 20 años.
- Ejemplo: "$200 al mes hoy" no es igual en 20 años; aclara el ajuste.

FORMATO HTML:
- <h1> título, <h2>/<h3> secciones, <p> párrafos cortos, <strong> claves, <ul>/<ol> listas. Sin estilos inline.
"""

if GEMINI_API_KEY:
    genai.configure(api_key=GEMINI_API_KEY)
else:
    logger.warning("GEMINI_API_KEY not found; content generation will fail.")


def slugify(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    text = re.sub(r"-+", "-", text).strip("-")
    return text or "post"


def generate_content(prompt: str, delay: float = GEMINI_RATE_LIMIT_DELAY, model_name: str | None = None) -> str | None:
    """Generates content using Gemini."""
    if not GEMINI_API_KEY:
        return None
    try:
        model = genai.GenerativeModel(model_name or GEMINI_MODEL)
        if delay:
            logger.info("Waiting %.1fs for Gemini rate limit...", delay)
            time.sleep(delay)
        response = model.generate_content(prompt)
        return response.text
    except Exception as exc:
        logger.error("Gemini generation failed: %s", exc)
        return None


def enforce_similarity_threshold(text: str, reference: str, label: str, threshold: float = SIMILARITY_THRESHOLD) -> bool:
    """Return True if similarity is below threshold. Logs and blocks when too similar."""
    if not reference or not text:
        return True
    ratio = SequenceMatcher(None, text.lower(), reference.lower()).ratio()
    if ratio >= threshold:
        logger.error(
            "Similarity check failed for %s (%.3f >= %.3f). Content too similar to source.",
            label,
            ratio,
            threshold,
        )
        return False
    logger.info("Similarity OK for %s (%.3f < %.3f)", label, ratio, threshold)
    return True


def extract_headlines(text: str) -> tuple[list[str], str]:
    """Extract HEADLINE: prefixed lines and return (headlines, cleaned_text)."""
    if not text:
        return [], text
    lines = text.splitlines()
    headlines = []
    content_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.upper().startswith("HEADLINE:"):
            headlines.append(stripped[9:].strip())
        else:
            content_lines.append(line)
    # Remove leading blank lines from content
    while content_lines and not content_lines[0].strip():
        content_lines.pop(0)
    return headlines, "\n".join(content_lines)


def generate_captions(content: str, count: int, delay: float = GEMINI_RATE_LIMIT_DELAY) -> list[str]:
    """Generate per-image captions tied to article text."""
    if not content or count <= 0:
        return [f"image {i+1}" for i in range(count)]
    prompt = (
        f"Given the article below, produce {count} concise image captions (5-12 words each) that match the themes. "
        "Output one caption per line, no numbering, no quotes.\n\nARTICLE:\n" + content[:6000]
    )
    captions_text = generate_content(prompt, delay=delay)
    if captions_text:
        captions = [line.strip() for line in captions_text.splitlines() if line.strip()]
        return captions[:count] if len(captions) >= count else captions + [f"image {i+1}" for i in range(count - len(captions))]
    return [f"image {i+1}" for i in range(count)]


def get_images(keyword: str, num_images: int = 5):
    """Fetches images from Pexels, Unsplash, then Pixabay until num_images collected."""
    images: list[dict] = []

    # Pexels
    if PEXELS_API_KEY and len(images) < num_images:
        try:
            headers = {'Authorization': PEXELS_API_KEY}
            url = f"https://api.pexels.com/v1/search?query={keyword}&per_page={num_images}"
            resp = SESSION.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
            if resp.ok:
                data = resp.json()
                for photo in data.get('photos', []):
                    images.append({
                        'url': photo['src']['large'],
                        'credit': f"Photo by {photo['photographer']} on Pexels",
                        'source': 'pexels',
                    })
        except Exception as exc:
            logger.warning("Pexels fetch failed: %s", exc)

    # Unsplash
    if UNSPLASH_ACCESS_KEY and len(images) < num_images:
        try:
            needed = num_images - len(images)
            headers = {'Authorization': f'Client-ID {UNSPLASH_ACCESS_KEY}'}
            url = f"https://api.unsplash.com/search/photos?query={keyword}&per_page={needed}"
            resp = SESSION.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
            if resp.ok:
                data = resp.json()
                for photo in data.get('results', []):
                    images.append({
                        'url': photo['urls']['regular'],
                        'credit': f"Photo by {photo['user']['name']} on Unsplash",
                        'source': 'unsplash',
                    })
        except Exception as exc:
            logger.warning("Unsplash fetch failed: %s", exc)

    # Pixabay fallback
    if PIXABAY_API_KEY and len(images) < num_images:
        try:
            needed = num_images - len(images)
            url = f"https://pixabay.com/api/?key={PIXABAY_API_KEY}&q={keyword}&image_type=photo&per_page={needed}"
            resp = SESSION.get(url, timeout=REQUEST_TIMEOUT)
            if resp.ok:
                data = resp.json()
                for hit in data.get('hits', []):
                    images.append({
                        'url': hit['largeImageURL'],
                        'credit': f"Image by {hit['user']} from Pixabay",
                        'source': 'pixabay',
                    })
        except Exception as exc:
            logger.warning("Pixabay fetch failed: %s", exc)

    return images[:num_images]


def save_images(images: list[dict], output_dir: str):
    """Downloads images to disk and returns list with local paths."""
    saved: list[dict] = []
    os.makedirs(output_dir, exist_ok=True)

    for idx, img in enumerate(images):
        try:
            resp = SESSION.get(img['url'], timeout=REQUEST_TIMEOUT)
            if not resp.ok:
                logger.warning("Image download failed (%s): %s", resp.status_code, img['url'])
                continue
            ext = img['url'].split('.')[-1].split('?')[0]
            if len(ext) > 4 or len(ext) < 2:
                ext = 'jpg'
            fname = f"image_{idx+1}.{ext}"
            fpath = os.path.join(output_dir, fname)
            with open(fpath, 'wb') as fh:
                fh.write(resp.content)
            saved.append({'path': fpath, 'credit': img['credit']})
        except Exception as exc:
            logger.warning("Failed saving image %s: %s", img.get('url'), exc)
    return saved


def authenticate_blogger():
    """Authenticates with Blogger API; returns service or None."""
    creds = None
    if os.path.exists('token.json'):
        creds = Credentials.from_authorized_user_file('token.json', BLOGGER_SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(BLOGGER_CLIENT_SECRET_FILE):
                logger.error("Client secret file missing: %s", BLOGGER_CLIENT_SECRET_FILE)
                return None
            flow = InstalledAppFlow.from_client_secrets_file(BLOGGER_CLIENT_SECRET_FILE, BLOGGER_SCOPES)
            creds = flow.run_local_server(port=0)
        with open('token.json', 'w') as token:
            token.write(creds.to_json())

    return build('blogger', 'v3', credentials=creds)


def post_to_blogger(service, blog_id: str, title: str, content: str, labels=None):
    try:
        body = {'kind': 'blogger#post', 'title': title, 'content': content}
        if labels:
            body['labels'] = labels
        result = service.posts().insert(blogId=blog_id, body=body).execute()
        logger.info("Blogger posted: %s", result.get('url'))
        return result.get('url')
    except Exception as exc:
        logger.error("Blogger post failed: %s", exc)
        return None


def post_to_substack(email: str, password: str, title: str, content: str, subtitle: str = "", publish: bool = False):
    logger.info("Authenticating with Substack...")
    api = SubstackApi(email=email, password=password)
    user_id = api.get_user_id()
    logger.info("Authenticated as user ID %s", user_id)

    post = SubstackPost(title=title, subtitle=subtitle, user_id=user_id)
    for paragraph in content.split('\n\n'):
        if paragraph.strip():
            post.add({'type': 'paragraph', 'content': paragraph.strip()})

    draft = api.post_draft(post.get_draft())
    draft_id = draft.get('id')
    logger.info("Substack draft created: %s", draft_id)

    if publish and draft_id:
        # Prepublish step is recommended by the lib; if it fails, publish may still work.
        try:
            api.prepublish_draft(draft_id)
        except Exception:
            logger.warning("prepublish_draft failed; attempting publish anyway")
        published = api.publish_draft(draft_id)
        logger.info("Substack published: %s", published.get('post_url'))
        return draft, published

    return draft, None


def write_metadata(run_dir: str, blogger_url: str | None, substack_info: dict | None):
    meta = {
        'blogger_url': blogger_url,
        'substack_draft': substack_info.get('draft') if substack_info else None,
        'substack_publish': substack_info.get('published') if substack_info else None,
    }
    with open(os.path.join(run_dir, 'run_metadata.json'), 'w', encoding='utf-8') as fh:
        json.dump(meta, fh, indent=2)


def main():
    parser = argparse.ArgumentParser(description="Blog + Substack pipeline")
    parser.add_argument("--keyword", required=True, help="Main keyword/topic")
    parser.add_argument("--output-dir", default=r"I:\youtube_pipeline\blogs", help="Output directory")
    parser.add_argument("--blog-id", default=DEFAULT_BLOG_ID, help="Blogger blog ID")
    parser.add_argument("--publish-substack", action="store_true", help="Publish Substack instead of draft only")
    parser.add_argument("--images", type=int, default=5, help="Number of images to fetch")
    parser.add_argument("--gemini-delay", type=float, default=GEMINI_RATE_LIMIT_DELAY, help="Seconds to sleep between Gemini calls to respect rate limits")
    parser.add_argument("--script-file", type=str, default=None, help="Path to YouTube script file to use as source material")
    parser.add_argument("--spanish-script", action="store_true", help="Generate only Spanish (LATAM) blogs. Default: both English and Spanish.")
    args = parser.parse_args()

    safe_keyword = slugify(args.keyword)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = os.path.join(args.output_dir, f"{safe_keyword}_{timestamp}")
    os.makedirs(run_dir, exist_ok=True)

    logger.info("Starting pipeline for '%s'", args.keyword)

    # Load source material if provided
    source_material = ""
    if args.script_file and os.path.exists(args.script_file):
        with open(args.script_file, 'r', encoding='utf-8') as f:
            source_material = f.read()
        logger.info("Loaded source material: %d chars from %s", len(source_material), args.script_file)

    # Build the source context block
    source_context = ""
    if source_material:
        source_context = f"""
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
SOURCE MATERIAL (DO NOT COPY - REWRITE IN YOUR OWN VOICE)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Use this as research and inspiration. Extract facts, data, and insights.
DO NOT copy sentences or phrases. Rewrite everything in the platform's voice.

{source_material}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
END SOURCE MATERIAL
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""

    # 1) Generate content for all platforms and languages
    lang_configs = []
    if args.spanish_script:
        lang_configs.append({
            "label": "ES",
            "suffix": "_es",
            "topic_instruction": f"\n\nTEMA: Escribe sobre '{args.keyword}'\n",
            "blogger_prompt": BLOGGER_BLOG_PROMPT_ES,
            "substack_prompt": SUBSTACK_BLOG_PROMPT_ES,
            "medium_prompt": MEDIUM_BLOG_PROMPT_ES,
        })
    else:
        lang_configs.append({
            "label": "EN",
            "suffix": "",
            "topic_instruction": f"\n\nTOPIC: Write about '{args.keyword}'\n",
            "blogger_prompt": BLOGGER_BLOG_PROMPT,
            "substack_prompt": SUBSTACK_BLOG_PROMPT,
            "medium_prompt": MEDIUM_BLOG_PROMPT,
        })
        lang_configs.append({
            "label": "ES",
            "suffix": "_es",
            "topic_instruction": f"\n\nTEMA: Escribe sobre '{args.keyword}'\n",
            "blogger_prompt": BLOGGER_BLOG_PROMPT_ES,
            "substack_prompt": SUBSTACK_BLOG_PROMPT_ES,
            "medium_prompt": MEDIUM_BLOG_PROMPT_ES,
        })

    all_headlines = []
    outputs = []

    for cfg in lang_configs:
        logger.info("Generating Blogger content (%s)...", cfg["label"])
        blogger_content = generate_content(cfg["blogger_prompt"] + source_context + cfg["topic_instruction"], delay=args.gemini_delay)

        logger.info("Generating Substack content (%s)...", cfg["label"])
        substack_content = generate_content(cfg["substack_prompt"] + source_context + cfg["topic_instruction"], delay=args.gemini_delay)

        logger.info("Generating Medium content (%s)...", cfg["label"])
        medium_content = generate_content(cfg["medium_prompt"] + source_context + cfg["topic_instruction"], delay=args.gemini_delay)

        if not blogger_content or not substack_content or not medium_content:
            logger.error("Content generation failed for %s; aborting.", cfg["label"])
            return

        blogger_headlines, blogger_content = extract_headlines(blogger_content)
        substack_headlines, substack_content = extract_headlines(substack_content)
        medium_headlines, medium_content = extract_headlines(medium_content)

        all_headlines.extend([f"[Blogger-{cfg['label']}] {h}" for h in blogger_headlines])
        all_headlines.extend([f"[Substack-{cfg['label']}] {h}" for h in substack_headlines])
        all_headlines.extend([f"[Medium-{cfg['label']}] {h}" for h in medium_headlines])

        if source_material:
            for label, content in [(f"Blogger-{cfg['label']}", blogger_content), (f"Substack-{cfg['label']}", substack_content), (f"Medium-{cfg['label']}", medium_content)]:
                if not enforce_similarity_threshold(content, source_material, label):
                    logger.error("Content too similar to source for %s. Aborting.", label)
                    return

        Path(run_dir, f"blogger_post{cfg['suffix']}.html").write_text(blogger_content, encoding="utf-8")
        Path(run_dir, f"substack_post{cfg['suffix']}.md").write_text(substack_content, encoding="utf-8")
        Path(run_dir, f"medium_post{cfg['suffix']}.md").write_text(medium_content, encoding="utf-8")

        logger.info("Generated: Blogger%s (%d chars), Substack%s (%d chars), Medium%s (%d chars)",
                    cfg['suffix'], len(blogger_content), cfg['suffix'], len(substack_content), cfg['suffix'], len(medium_content))

        outputs.append((cfg, blogger_content, substack_content, medium_content))

    # Save headline options
    if all_headlines:
        Path(run_dir, "headline_options.txt").write_text("\n".join(all_headlines), encoding="utf-8")
        logger.info("Saved %d headline options to headline_options.txt", len(all_headlines))
    
    if not blogger_content or not substack_content or not medium_content:
        logger.error("Content generation failed; aborting.")
        return

    # Extract headlines from each platform's content
    blogger_headlines, blogger_content = extract_headlines(blogger_content)
    substack_headlines, substack_content = extract_headlines(substack_content)
    medium_headlines, medium_content = extract_headlines(medium_content)
    
    suffix = "_es" if args.spanish_script else ""
    label_tag = "ES" if args.spanish_script else "EN"

    # Save all headline options to a single file
    all_headlines = []
    all_headlines.extend([f"[Blogger-{label_tag}] {h}" for h in blogger_headlines])
    all_headlines.extend([f"[Substack-{label_tag}] {h}" for h in substack_headlines])
    all_headlines.extend([f"[Medium-{label_tag}] {h}" for h in medium_headlines])
    if all_headlines:
        Path(run_dir, f"headline_options{suffix}.txt").write_text("\n".join(all_headlines), encoding="utf-8")
        logger.info("Saved %d headline options to headline_options%s.txt", len(all_headlines), suffix)
    
    # Similarity check against source material
    if source_material:
        for label, content in [(f"Blogger-{label_tag}", blogger_content), (f"Substack-{label_tag}", substack_content), (f"Medium-{label_tag}", medium_content)]:
            if not enforce_similarity_threshold(content, source_material, label):
                logger.error("Content too similar to source for %s. Aborting.", label)
                return
    
    Path(run_dir, f"blogger_post{suffix}.html").write_text(blogger_content, encoding="utf-8")
    Path(run_dir, f"substack_post{suffix}.md").write_text(substack_content, encoding="utf-8")
    Path(run_dir, f"medium_post{suffix}.md").write_text(medium_content, encoding="utf-8")
    
    logger.info("Generated: Blogger%s (%d chars), Substack%s (%d chars), Medium%s (%d chars)",
                suffix, len(blogger_content), suffix, len(substack_content), suffix, len(medium_content))

    # 2) Images with AI-generated captions
    images = get_images(args.keyword, num_images=args.images)
    saved_images = save_images(images, run_dir)
    
    # Generate contextual captions for images
    # Use first available content (EN preferred, else ES) for captions
    primary_content = None
    for _, b, s, m in outputs:
        primary_content = b or s or m
        if primary_content:
            break
    captions = generate_captions(primary_content or "", len(saved_images), delay=args.gemini_delay)
    
    # Save credits and captions
    Path(run_dir, "image_credits.txt").write_text(
        "\n".join(f"{os.path.basename(img['path'])}: {img['credit']}" for img in saved_images),
        encoding="utf-8",
    )
    Path(run_dir, "image_captions.txt").write_text(
        "\n".join(f"{os.path.basename(saved_images[i]['path'])}: {captions[i]}" for i in range(len(saved_images))),
        encoding="utf-8",
    )
    logger.info("Generated %d image captions", len(captions))

    # 3) Tweets (both languages when both generated)
    for cfg, _, _, _ in outputs:
        if cfg["label"] == "ES":
            tweets_prompt = (
                f"Escribe 2 tuits en español promoviendo un post de blog sobre '{args.keyword}' y 2 tuits promoviendo "
                f"un newsletter de Substack sobre '{args.keyword}'. Incluye hashtags."
            )
        else:
            tweets_prompt = (
                f"Write 2 tweets promoting a blog post about '{args.keyword}' and 2 tweets promoting "
                f"a Substack newsletter about '{args.keyword}'. Include hashtags."
            )
        tweets_content = generate_content(tweets_prompt) or ""
        Path(run_dir, f"tweets{cfg['suffix']}.txt").write_text(tweets_content, encoding="utf-8")

    # 4) Blogger post
    blogger_url = None
    substack_info = None

    # Auto-post only English content (suffix "") to Blogger/Substack to avoid double posting
    for cfg, blogger_content, substack_content, _ in outputs:
        if cfg["suffix"]:
            continue
        if args.blog_id:
            service = authenticate_blogger()
            if service:
                blogger_url = post_to_blogger(service, args.blog_id, f"Insights on {args.keyword}", blogger_content, labels=[args.keyword])
            else:
                logger.warning("Skipping Blogger posting (auth failed)")
        if SUBSTACK_EMAIL and SUBSTACK_PASSWORD:
            draft, published = post_to_substack(
                SUBSTACK_EMAIL,
                SUBSTACK_PASSWORD,
                f"Deep Dive: {args.keyword}",
                substack_content,
                publish=args.publish_substack,
            )
            substack_info = {"draft": draft, "published": published}
        else:
            logger.warning("Skipping Substack (missing SUBSTACK_EMAIL/PASSWORD)")

    write_metadata(run_dir, blogger_url, substack_info)
    logger.info("Done. Outputs in %s", run_dir)


if __name__ == "__main__":
    main()
