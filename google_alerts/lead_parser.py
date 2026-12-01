"""
lead_parser.py
--------------
Uses OpenAI's API to parse Google Alerts email content and extract
structured lead information: project name, location, state, and a brief summary.

Updated with 'Detective' logic:
- More aggressive in finding locations (looks for landmarks, counties, or news sources).
- Does not discard leads if location is missing; uses 'Unknown' instead.
- Provides reasoning for skipped items in logs.
"""

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Optional, List
from html.parser import HTMLParser

import requests
import trafilatura
from openai import OpenAI

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------
# Data Model
# ------------------------------------------------------------------

@dataclass
class ParsedLead:
    """Represents a single lead extracted from a Google Alerts email."""
    project_name: str = ""
    location: str = ""           # City, State (e.g., "Austin, TX")
    state_abbr: str = ""         # Two-letter state abbreviation (e.g., "TX")
    region: str = "Unknown"      # Mapped region (e.g., "Southwest")
    summary: str = ""            # Brief description of the project
    source_url: str = ""         # URL of the original news article
    article_summary: str = ""    # LLM summary of the fetched article (fallback: email summary)
    email_subject: str = ""
    email_received_at: str = ""
    raw_snippet: str = ""        # The raw text snippet from the alert
    reasoning: str = ""          # AI's reasoning for extraction


# ------------------------------------------------------------------
# HTML Stripping Utility
# ------------------------------------------------------------------

class _HTMLStripper(HTMLParser):
    """Minimal HTML parser that extracts plain text and href links."""

    def __init__(self):
        super().__init__()
        self.text_parts = []
        self.links = []
        self._in_anchor = False
        self._current_href = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            attrs_dict = dict(attrs)
            href = attrs_dict.get("href", "")
            # Google Alerts wraps URLs in a redirect; extract the real URL
            real_url = _extract_real_url(href)
            self._current_href = real_url
            self._in_anchor = True

    def handle_endtag(self, tag):
        if tag == "a":
            self._in_anchor = False
            self._current_href = None

    def handle_data(self, data):
        stripped = data.strip()
        if stripped:
            self.text_parts.append(stripped)
            if self._in_anchor and self._current_href:
                self.links.append((stripped, self._current_href))

    def get_text(self) -> str:
        return " ".join(self.text_parts)


def _extract_real_url(google_redirect_url: str) -> str:
    """Extract the real destination URL from a Google redirect URL."""
    match = re.search(r"[?&]url=([^&]+)", google_redirect_url)
    if match:
        from urllib.parse import unquote
        return unquote(match.group(1))
    return google_redirect_url


def strip_html(html_content: str) -> tuple[str, list[tuple[str, str]]]:
    """
    Strip HTML tags from content, returning plain text and a list of (text, url) link tuples.
    Limits output to 4000 characters to stay within token limits.
    """
    stripper = _HTMLStripper()
    stripper.feed(html_content)
    plain_text = stripper.get_text()
    # Increased limit to handle long digests (approx 12,000 chars)
    return plain_text[:12000], stripper.links[:50]


# ------------------------------------------------------------------
# LLM Parser
# ------------------------------------------------------------------

SYSTEM_PROMPT = """You are a specialized lead generation assistant for a construction/development company.
Your goal is to extract ALL specific project leads from the email provided (which could be a Google Alert digest or a Website Contact Form submission).

INSTRUCTIONS:
1. Identify EVERY specific construction, development, or infrastructure project mentioned.
2. If the email is a "Submission summary" (website contact form):
   - project_name: Use the 'Subject' or 'Message' content to create a title (e.g., "Inquiry from [Name] re: [Topic]").
   - location: Extract from the 'Message' body (e.g., "Raleigh, NC").
   - summary: Include the contact's name and email in the summary so the sales team can reach out.
3. If the email is a Google Alert:
   - project_name: The name of the project or development.
   - location: The city or area. If not explicitly mentioned, BE A DETECTIVE: look for clues like news source names.
   - state_abbr: The 2-letter state abbreviation.
   - summary: A one-sentence description.
4. DO NOT DISCARD: If a project is clearly a lead but location is missing, set location and state_abbr to 'Unknown'.
5. IGNORE: General news about laws or broad trends without a specific project.

Always respond with valid JSON only. Format:
[
  {
    "project_name": "...",
    "location": "...",
    "state_abbr": "...",
    "summary": "...",
    "source_url": "...",
    "reasoning": "..."
  }
]"""

ARTICLE_SUMMARY_PROMPT = """You are a sales assistant for a commercial pool construction company.
Summarize the following news article in 2-3 sentences for a sales team deciding whether to pursue the lead.
Focus on: the project type and scope, its stage (planning, design, out to bid, under construction),
budget or dollar figures if mentioned, location, and any key decision-makers or organizations named.
Be concise and factual."""

_ARTICLE_FETCH_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}


class LeadParser:
    """Parses Google Alerts email content using an LLM to extract structured leads."""

    def __init__(self, config: dict, region_mapping: dict):
        self.client = OpenAI(api_key=config["api_key"])
        self.model = config.get("model", "gpt-4o")
        self.region_mapping = region_mapping
        # Build reverse lookup: state_abbr -> region
        self._state_to_region: dict[str, str] = {}
        for region, states in region_mapping.items():
            for state in states:
                self._state_to_region[state.upper()] = region

    def map_region(self, state_abbr: str) -> str:
        """Map a state abbreviation to a sales region."""
        return self._state_to_region.get(state_abbr.upper(), "Unknown")

    def parse_email(self, email: dict) -> List[ParsedLead]:
        """Parse a single Google Alerts email and return a list of ParsedLead objects."""
        plain_text, links = strip_html(email.get("body_html", ""))

        if not plain_text.strip():
            logger.warning(f"Empty email body for subject: {email.get('subject', 'N/A')}")
            return []

        # Build context with links appended
        link_context = ""
        if links:
            link_context = "\n\nLinks found in email:\n" + "\n".join(
                f"- {text}: {url}" for text, url in links[:10]
            )

        user_content = f"Email Subject: {email.get('subject', '')}\n\n{plain_text}{link_context}"

        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                temperature=0.1,
                max_tokens=4000, # Increased to handle long lists of leads
                response_format={"type": "json_object"} if "gpt-4o" in self.model else None
            )
            raw_output = response.choices[0].message.content.strip()
            
            # Handle potential JSON object wrapper if LLM adds one
            data = json.loads(raw_output)
            extracted = data.get("leads", data) if isinstance(data, dict) and "leads" in data else data
            
            if not isinstance(extracted, list):
                extracted = [extracted]

        except Exception as e:
            logger.error(f"LLM parsing failed: {e}")
            return []

        leads = []
        for item in extracted:
            if not item.get("project_name"):
                continue
            
            state = item.get("state_abbr", "").upper().strip()
            # Clean up state if it's 'UNKNOWN'
            if state == "UNKNOWN": state = ""
            
            region = self.map_region(state) if state else "Unknown"
            
            lead = ParsedLead(
                project_name=item.get("project_name", "").strip(),
                location=item.get("location", "").strip(),
                state_abbr=state,
                region=region,
                summary=item.get("summary", "").strip(),
                source_url=item.get("source_url", "").strip() or email.get("web_link", ""),
                email_subject=email.get("subject", ""),
                email_received_at=email.get("received_at", ""),
                raw_snippet=plain_text[:500],
                reasoning=item.get("reasoning", "")
            )
            leads.append(lead)
            logger.info(f"Extracted: '{lead.project_name}' | Location: {lead.location} ({lead.region}) | Reasoning: {lead.reasoning}")

        return leads

    def summarize_article(self, url: str) -> str:
        """
        Fetch the article at `url`, extract the body text, and produce a short
        sales-focused summary. Returns an empty string if the article can't be
        fetched or summarized (caller should fall back to lead.summary).
        """
        if not url:
            return ""

        try:
            resp = requests.get(url, headers=_ARTICLE_FETCH_HEADERS, timeout=20)
            resp.raise_for_status()
        except Exception as e:
            logger.warning(f"Article fetch failed for {url}: {e}")
            return ""

        article_text = trafilatura.extract(resp.text) or ""
        if len(article_text.strip()) < 200:
            logger.warning(f"Little or no article text extracted from {url}")
            return ""

        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": ARTICLE_SUMMARY_PROMPT},
                    {"role": "user", "content": article_text[:15000]},
                ],
                temperature=0.3,
                max_tokens=300,
            )
            return response.choices[0].message.content.strip()
        except Exception as e:
            logger.error(f"Article summarization failed for {url}: {e}")
            return ""
