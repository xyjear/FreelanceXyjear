from __future__ import annotations

import re
import html as html_mod
from dataclasses import dataclass
from datetime import datetime, timezone

import feedparser


@dataclass(frozen=True)
class RSSItem:
    guid: str
    title: str
    description: str
    link: str
    published: str


def _strip_html(text: str) -> str:
    """Remove HTML tags from text."""
    clean = re.sub(r"<[^>]+>", " ", text)
    clean = html_mod.unescape(clean)
    return re.sub(r"\s+", " ", clean).strip()


def _parse_date(date_str: str | None) -> str:
    """Parse RSS date to ISO format string."""
    if not date_str:
        return datetime.now(timezone.utc).isoformat()

    # Try common date formats
    from email.utils import parsedate_to_datetime
    try:
        dt = parsedate_to_datetime(date_str)
        return dt.isoformat()
    except Exception:
        pass

    return datetime.now(timezone.utc).isoformat()


async def fetch_rss(url: str, limit: int = 25) -> list[RSSItem]:
    """Fetch and parse an RSS feed.

    Args:
        url: RSS feed URL
        limit: Max items to return

    Returns:
        List of RSSItem with cleaned content
    """
    # feedparser.parse is synchronous, run in executor
    import asyncio
    loop = asyncio.get_running_loop()

    def _parse() -> list[RSSItem]:
        feed = feedparser.parse(url)
        items = []
        for entry in feed.entries[:limit]:
            guid = entry.get("id") or entry.get("link", "")
            title = entry.get("title", "")
            description_raw = entry.get("description") or entry.get("summary", "")
            description = _strip_html(description_raw)
            link = entry.get("link", "")
            published = _parse_date(entry.get("published") or entry.get("updated"))

            items.append(RSSItem(
                guid=guid,
                title=title,
                description=description,
                link=link,
                published=published,
            ))
        return items

    return await loop.run_in_executor(None, _parse)
