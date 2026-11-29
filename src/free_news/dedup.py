"""Headline normalization and fuzzy deduplication."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Iterable

from free_news.rss import RawArticle


_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
_WHITESPACE_RE = re.compile(r"\s+")


def normalize_title(title: str) -> str:
    """Strip trailing publisher suffix and normalize text for similarity comparison."""
    headline = title.rsplit(" - ", 1)[0] if " - " in title else title
    lowered = headline.strip().lower()
    cleaned = _NON_ALNUM_RE.sub(" ", lowered)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def is_duplicate_article(
    norm_title: str,
    link: str,
    seen_titles: Iterable[str],
    seen_links: set[str],
    similarity_threshold: float = 0.88,
) -> bool:
    """Check whether an article matches a previously seen link or near-identical headline."""
    if link and link in seen_links:
        return True
    if not norm_title:
        return False
    for existing in seen_titles:
        if norm_title == existing:
            return True
        if SequenceMatcher(None, norm_title, existing).ratio() >= similarity_threshold:
            return True
    return False


def filter_new_articles(
    candidates: list[RawArticle],
    seen_titles: list[str],
    seen_links: list[str],
    country_code: str,
    genre: str,
    time_period: str,
    search_tag: str,
    search_step: int,
    similarity_threshold: float = 0.88,
    fetched_at: datetime | None = None,
) -> tuple[list[dict], list[str], list[str], int]:
    """Filter candidate articles against seen sets and return tagged records."""
    updated_titles = list(seen_titles)
    updated_links_list = list(seen_links)
    seen_links_set = set(seen_links)

    now_iso = (fetched_at or datetime.now(timezone.utc)).isoformat()
    new_records: list[dict] = []
    duplicate_count = 0

    for item in candidates:
        norm_title = normalize_title(item.title)
        if is_duplicate_article(
            norm_title=norm_title,
            link=item.link,
            seen_titles=updated_titles,
            seen_links=seen_links_set,
            similarity_threshold=similarity_threshold,
        ):
            duplicate_count += 1
            continue

        if norm_title:
            updated_titles.append(norm_title)
        if item.link:
            seen_links_set.add(item.link)
            updated_links_list.append(item.link)

        new_records.append(
            {
                "country": country_code,
                "genre": genre,
                "time_period": time_period,
                "search_tag": search_tag,
                "search_step": search_step,
                "title": item.title,
                "source": item.source,
                "source_url": item.source_url,
                "published_at": item.published_at,
                "link": item.link,
                "fetched_at": now_iso,
            }
        )

    return new_records, updated_titles, updated_links_list, duplicate_count
