"""Memos Dashboard API - serves calendar data and static files."""

import json
import logging
import re
import subprocess
import time
from html import unescape
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

logger = logging.getLogger("uvicorn.error")

app = FastAPI()

# Simple in-memory cache
_cache: dict = {"data": None, "expires": 0}
CACHE_TTL = 60  # 1 minute

# Meeting URL patterns
_MEETING_PATTERNS = [
    re.compile(r"https?://[\w.-]*zoom\.us/j/[\w?=&.%-]+", re.IGNORECASE),
    re.compile(r"https?://meet\.google\.com/[\w-]+", re.IGNORECASE),
    re.compile(r"https?://teams\.microsoft\.com/[\w/?.=&%-]+", re.IGNORECASE),
    re.compile(r"https?://[\w.-]*webex\.com/[\w/?.=&%-]+", re.IGNORECASE),
]


def _strip_html(text: str) -> str:
    """Remove HTML tags and decode entities."""
    text = re.sub(r"<[^>]+>", " ", text)
    text = unescape(text)
    return text


def _extract_meeting_links(ev: dict) -> list[dict]:
    """Extract meeting links from event data."""
    links: dict[str, str] = {}  # url -> label, deduplicate by URL

    # 1. conferenceData entryPoints (most reliable)
    conf = ev.get("conferenceData", {})
    for ep in conf.get("entryPoints", []):
        if ep.get("entryPointType") == "video":
            uri = ep.get("uri", "").strip()
            if uri:
                label = conf.get("conferenceSolution", {}).get("name", "Meeting")
                links[uri] = label

    # 2. hangoutLink fallback
    hangout = ev.get("hangoutLink", "").strip()
    if hangout and hangout not in links:
        links[hangout] = "Google Meet"

    # 3. Extract from description and location (HTML stripped)
    text_sources = []
    desc = ev.get("description", "")
    if desc:
        text_sources.append(_strip_html(desc))
    loc = ev.get("location", "")
    if loc:
        text_sources.append(_strip_html(loc))

    combined = " ".join(text_sources)
    for pattern in _MEETING_PATTERNS:
        for match in pattern.finditer(combined):
            url = match.group(0).rstrip(".,;)")
            if url not in links:
                if "zoom.us" in url:
                    links[url] = "Zoom"
                elif "meet.google.com" in url:
                    links[url] = "Google Meet"
                elif "teams.microsoft.com" in url:
                    links[url] = "Microsoft Teams"
                elif "webex.com" in url:
                    links[url] = "Webex"

    return [{"url": url, "label": label} for url, label in links.items()]


def _fetch_calendar_events() -> list[dict]:
    """Fetch today's events from Google Calendar via gog CLI."""
    now = time.time()
    if _cache["data"] is not None and now < _cache["expires"]:
        return _cache["data"]

    result = subprocess.run(
        ["gog", "calendar", "list", "--today", "-j", "--results-only"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        logger.warning("gog failed (rc=%d): %s", result.returncode, result.stderr)
        return _cache["data"] or []

    events = json.loads(result.stdout)

    # Filter to timed events (exclude all-day events like workingLocation)
    timed_events = []
    for ev in events:
        start = ev.get("start", {})
        end = ev.get("end", {})
        if "dateTime" not in start or "dateTime" not in end:
            continue

        meeting_links = _extract_meeting_links(ev)

        timed_events.append(
            {
                "summary": ev.get("summary", "(no title)"),
                "start": start["dateTime"],
                "end": end["dateTime"],
                "status": ev.get("status", "confirmed"),
                "eventType": ev.get("eventType", "default"),
                "htmlLink": ev.get("htmlLink", ""),
                "meetingLinks": meeting_links,
            }
        )

    _cache["data"] = timed_events
    _cache["expires"] = now + CACHE_TTL
    return timed_events


@app.get("/api/cal/today")
def get_today_events(refresh: bool = False):
    """Return today's calendar events. Pass ?refresh=true to bypass cache."""
    if refresh:
        _cache["expires"] = 0
    return _fetch_calendar_events()


# Serve index.html at root
@app.get("/")
def index():
    return FileResponse(Path(__file__).parent / "index.html")
