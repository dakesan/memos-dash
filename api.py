"""Memos Dashboard API - serves calendar data and static files."""

import json
import logging
import os
import re
import subprocess
import time
from datetime import datetime, timedelta
from html import unescape
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

logger = logging.getLogger("uvicorn.error")

app = FastAPI()

# Simple in-memory cache, keyed by calendar day so a previous day's events are
# never served from the cache or as a failure fallback.
_cache: dict = {"data": None, "expires": 0, "day": None}
CACHE_TTL = 60  # 1 minute


class CalendarUnavailable(Exception):
    """Raised when events cannot be fetched and no same-day cache is available."""

# Calendar timezone
_TZ = ZoneInfo("Asia/Tokyo")

GOG_ACCOUNT = os.environ.get("GOG_ACCOUNT", "ho@logomix.bio")
# gog stores tokens in a file keyring; the unlock password lives in this file
# so the systemd unit does not have to carry a copy of it.
_GOG_KEYRING_PASSWORD_FILE = Path.home() / ".config/gogcli/keyring-password"


def _gog_env() -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("GOG_KEYRING_BACKEND", "file")
    if "GOG_KEYRING_PASSWORD" not in env and _GOG_KEYRING_PASSWORD_FILE.is_file():
        env["GOG_KEYRING_PASSWORD"] = _GOG_KEYRING_PASSWORD_FILE.read_text().strip()
    return env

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
    """Fetch today's events from Google Calendar via gog CLI.

    The cache is keyed by calendar day, so an entry from a previous day is never
    returned. When gog fails we only fall back to cached data that belongs to
    *today*; otherwise we raise CalendarUnavailable so the caller can surface an
    error instead of silently showing the wrong day's events.
    """
    now = time.time()
    today = datetime.now(_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    day_key = today.date().isoformat()

    if (
        _cache["data"] is not None
        and _cache["day"] == day_key
        and now < _cache["expires"]
    ):
        return _cache["data"]

    def _fallback_or_raise(reason: str) -> list[dict]:
        # Reuse cached data only when it is from today; never serve another day.
        if _cache["data"] is not None and _cache["day"] == day_key:
            logger.warning("%s; serving cached same-day data", reason)
            return _cache["data"]
        logger.warning("%s; no same-day cache available", reason)
        raise CalendarUnavailable(reason)

    cmd = [
        "gog", "calendar", "events", "primary",
        "--from", today.isoformat(),
        "--to", (today + timedelta(days=1)).isoformat(),
        "--all-pages", "--json", "--no-input",
        "--account", GOG_ACCOUNT,
    ]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
            env=_gog_env(),
        )
    except subprocess.TimeoutExpired:
        return _fallback_or_raise("gog timed out after 30s")
    except OSError as exc:
        return _fallback_or_raise(f"gog could not be executed: {exc}")

    if result.returncode != 0:
        return _fallback_or_raise(
            f"gog failed (rc={result.returncode}): {result.stderr.strip()}"
        )

    try:
        raw = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        return _fallback_or_raise(f"gog returned invalid JSON: {exc}")
    # gog returns {"events": [...]}; also accept the raw API {"items": [...]} or a bare list
    if isinstance(raw, dict):
        events = raw.get("items", raw.get("events", []))
    else:
        events = raw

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
    _cache["day"] = day_key
    return timed_events


@app.get("/api/cal/today")
def get_today_events(refresh: bool = False):
    """Return today's calendar events. Pass ?refresh=true to bypass cache."""
    if refresh:
        _cache["expires"] = 0
    try:
        return _fetch_calendar_events()
    except CalendarUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


# Serve index.html at root
@app.get("/")
def index():
    return FileResponse(Path(__file__).parent / "index.html")
