"""Google News RSS client for search and direct general nation feeds (no heuristics)."""

from __future__ import annotations

import time
from calendar import timegm
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote_plus

import feedparser
import httpx

from free_news.config import CountrySpec, TimeWindow


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class RawArticle:
    """Single parsed RSS entry before deduplication."""

    title: str
    source: str
    published_at: str
    published_dt: datetime | None
    link: str
    guid: str
    source_url: str = ""


@dataclass(frozen=True)
class RSSFetchResult:
    """Outcome of a single RSS fetch + date-window filter step."""

    url: str
    status_code: int | None
    articles: list[RawArticle]
    total_parsed: int
    filtered_out_old: int
    error: str | None = None


def build_google_news_rss_url(
    query: str,
    country: CountrySpec,
    time_window: TimeWindow,
) -> str:
    """Construct a Google News RSS search URL scoped to query, country, and window."""
    effective_query = query.strip()
    if country.geo_term and country.geo_term.lower() not in effective_query.lower():
        effective_query = f"{effective_query} {country.geo_term}"
    q_value = quote_plus(f"{effective_query} when:{time_window.when_token}")
    return (
        "https://news.google.com/rss/search"
        f"?q={q_value}&hl={country.hl}&gl={country.gl}&ceid={country.ceid}"
    )


def build_general_nation_rss_urls(country: CountrySpec) -> list[str]:
    """Construct direct nation Top Stories & Nation section RSS URLs without search tags."""
    params = f"hl={country.hl}&gl={country.gl}&ceid={country.ceid}"
    return [
        f"https://news.google.com/rss?{params}",
        f"https://news.google.com/rss/headlines/section/topic/NATION?{params}",
    ]


def _extract_published_dt(entry: dict) -> datetime | None:
    parsed_struct = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed_struct:
        return None
    timestamp = timegm(parsed_struct)
    return datetime.fromtimestamp(timestamp, tz=timezone.utc)


def _extract_source(entry: dict, title: str) -> tuple[str, str]:
    source_meta = entry.get("source")
    source_url = ""
    source_title = ""
    if isinstance(source_meta, dict):
        source_url = str(source_meta.get("href", "")).strip()
        if source_meta.get("title"):
            source_title = str(source_meta["title"]).strip()
    if not source_title and " - " in title:
        source_title = title.rsplit(" - ", 1)[1].strip()
    return source_title, source_url


def parse_rss_feed(xml_text: str, cutoff_utc: datetime) -> tuple[list[RawArticle], int, int]:
    """Parse RSS XML and keep entries published at or after cutoff_utc."""
    feed = feedparser.parse(xml_text)
    entries = list(feed.entries or [])
    kept: list[RawArticle] = []
    filtered_out_old = 0

    for entry in entries:
        published_dt = _extract_published_dt(entry)
        if published_dt is not None and published_dt < cutoff_utc:
            filtered_out_old += 1
            continue

        title = str(entry.get("title", "")).strip()
        link = str(entry.get("link", "")).strip()
        if not title or not link:
            continue

        guid = str(entry.get("id") or entry.get("guid") or link).strip()
        source, source_url = _extract_source(entry, title)
        published_at = published_dt.isoformat() if published_dt else str(entry.get("published", "")).strip()
        kept.append(
            RawArticle(
                title=title,
                source=source,
                source_url=source_url,
                published_at=published_at,
                published_dt=published_dt,
                link=link,
                guid=guid,
            )
        )

    return kept, len(entries), filtered_out_old


class GoogleNewsRSSClient:
    """Polite HTTP client for fetching and date-filtering Google News RSS feeds."""

    def __init__(
        self,
        delay_sec: float = 1.0,
        timeout_sec: float = 15.0,
        max_retries: int = 2,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.delay_sec = delay_sec
        self.timeout_sec = timeout_sec
        self.max_retries = max(0, max_retries)
        self._http_client = http_client
        self._last_request_monotonic: float | None = None

    def _respect_rate_limit(self) -> None:
        if self.delay_sec <= 0 or self._last_request_monotonic is None:
            return
        elapsed = time.monotonic() - self._last_request_monotonic
        remaining = self.delay_sec - elapsed
        if remaining > 0:
            time.sleep(remaining)

    def _request_once(self, url: str) -> httpx.Response:
        if self._http_client is not None:
            return self._http_client.get(
                url,
                headers={"User-Agent": DEFAULT_USER_AGENT},
                timeout=self.timeout_sec,
                follow_redirects=True,
            )
        with httpx.Client(
            headers={"User-Agent": DEFAULT_USER_AGENT},
            timeout=self.timeout_sec,
            follow_redirects=True,
        ) as client:
            return client.get(url)

    def _fetch_url(self, url: str, cutoff_utc: datetime) -> RSSFetchResult:
        self._respect_rate_limit()
        response: httpx.Response | None = None
        last_error_msg: str | None = None
        last_status: int | None = None

        for attempt in range(self.max_retries + 1):
            if attempt > 0 and self.delay_sec > 0:
                time.sleep(min(4.0, self.delay_sec * attempt))
            try:
                response = self._request_once(url)
                self._last_request_monotonic = time.monotonic()
                response.raise_for_status()
                last_error_msg = None
                break
            except httpx.HTTPStatusError as exc:
                last_status = exc.response.status_code if exc.response is not None else None
                last_error_msg = (
                    f"HTTP {last_status} rate limited by Google News RSS"
                    if last_status == 429
                    else f"HTTP {last_status} error fetching RSS: {exc}"
                )
                if last_status not in {429, 500, 502, 503, 504}:
                    break
            except httpx.RequestError as exc:
                last_status = None
                last_error_msg = f"Network error fetching RSS: {exc}"

        if last_error_msg is not None or response is None:
            return RSSFetchResult(
                url=url,
                status_code=last_status,
                articles=[],
                total_parsed=0,
                filtered_out_old=0,
                error=last_error_msg or "Unknown RSS fetch failure",
            )

        articles, total_parsed, filtered_out_old = parse_rss_feed(response.text, cutoff_utc=cutoff_utc)
        return RSSFetchResult(
            url=url,
            status_code=response.status_code,
            articles=articles,
            total_parsed=total_parsed,
            filtered_out_old=filtered_out_old,
            error=None,
        )

    def fetch(
        self,
        query: str,
        country: CountrySpec,
        time_window: TimeWindow,
        now: datetime | None = None,
    ) -> RSSFetchResult:
        """Fetch and parse RSS search items for the given query, country, and time window."""
        url = build_google_news_rss_url(query=query, country=country, time_window=time_window)
        return self._fetch_url(url=url, cutoff_utc=time_window.cutoff_utc(now=now))

    def fetch_general(
        self,
        country: CountrySpec,
        time_window: TimeWindow,
        now: datetime | None = None,
    ) -> RSSFetchResult:
        """Fetch general Top Stories and Nation section RSS items without search keywords."""
        urls = build_general_nation_rss_urls(country=country)
        cutoff = time_window.cutoff_utc(now=now)
        combined: list[RawArticle] = []
        seen_links: set[str] = set()
        total_parsed = 0
        filtered_out_old = 0
        errors: list[str] = []
        last_status: int | None = None

        for url in urls:
            res = self._fetch_url(url=url, cutoff_utc=cutoff)
            if res.status_code is not None:
                last_status = res.status_code
            if res.error:
                errors.append(res.error)
                continue
            total_parsed += res.total_parsed
            filtered_out_old += res.filtered_out_old
            for item in res.articles:
                if item.link not in seen_links:
                    seen_links.add(item.link)
                    combined.append(item)

        if not combined and len(errors) == len(urls):
            return RSSFetchResult(
                url=" | ".join(urls),
                status_code=last_status,
                articles=[],
                total_parsed=0,
                filtered_out_old=0,
                error="; ".join(errors),
            )

        return RSSFetchResult(
            url=" | ".join(urls),
            status_code=last_status or 200,
            articles=combined,
            total_parsed=total_parsed,
            filtered_out_old=filtered_out_old,
            error=None,
        )
