"""Batched HTTP/2 Google News URL decoding and pooled concurrent article text extraction."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Callable, Literal
from urllib.parse import urlparse

import httpx
import trafilatura
from googlenewsdecoder import GoogleDecoder, GoogleDecoderAsync

from free_news.config import ExtractionConfig
from free_news.rss import DEFAULT_USER_AGENT


ExtractionStatus = Literal[
    "extracted",
    "decode_failed",
    "blocked_or_paywall",
    "fetch_error",
    "empty",
    "skipped_limit",
]

_BLOCK_MARKERS: tuple[str, ...] = (
    "cf-browser-verification",
    "attention required! | cloudflare",
    "enable javascript and cookies to continue",
    "verify you are human",
    "access to this page has been denied",
    "pardon our interruption",
    "please verify you are a human",
)

_HTML_MIME_TOKENS: tuple[str, ...] = ("text/html", "application/xhtml+xml")
_RETRYABLE_HTTP_STATUSES = frozenset({500, 502, 503, 504})


@dataclass(frozen=True)
class DecodeResult:
    """Outcome of resolving a single Google News RSS link to its publisher URL."""

    original_url: str
    decoded_url: str | None
    error: str | None = None


@dataclass(frozen=True)
class ExtractionResult:
    """Outcome of fetching and extracting clean text from one article URL."""

    link: str
    resolved_url: str | None
    status: ExtractionStatus
    error: str | None = None
    article_text: str = ""
    word_count: int = 0
    extracted_author: str = ""
    extracted_date: str = ""


def is_google_news_url(url: str) -> bool:
    """Return True when the URL points to Google News RSS/article wrappers."""
    host = urlparse(url.strip()).netloc.lower().split(":")[0]
    return host == "news.google.com" or host.endswith(".news.google.com")


def _extract_host(url: str) -> str:
    return urlparse(url.strip()).netloc.lower().split(":")[0]


def _has_block_marker(html: str) -> bool:
    sample = html[:65536].lower()
    return any(marker in sample for marker in _BLOCK_MARKERS)


def _is_html_content_type(content_type: str, body: str = "") -> bool:
    if not content_type:
        return True
    lowered = content_type.lower()
    if any(token in lowered for token in _HTML_MIME_TOKENS):
        return True
    if "text/plain" in lowered:
        head = body.lstrip()[:32].lower()
        return head.startswith(("<!doctype html", "<html"))
    return False


def _read_trafilatura_fields(doc: Any) -> tuple[str, str, str]:
    if doc is None:
        return "", "", ""
    data = doc.as_dict() if hasattr(doc, "as_dict") else doc
    if isinstance(data, dict):
        text = str(data.get("text") or "").strip()
        author = str(data.get("author") or "").strip()
        date = str(data.get("date") or "").strip()
        return text, author, date
    text = str(getattr(doc, "text", "") or "").strip()
    author = str(getattr(doc, "author", "") or "").strip()
    date = str(getattr(doc, "date", "") or "").strip()
    return text, author, date


def _parse_decoder_response(original_url: str, response: dict[str, Any] | Any) -> DecodeResult:
    if not isinstance(response, dict):
        return DecodeResult(original_url=original_url, decoded_url=None, error="Invalid decoder response")
    ok = bool(response.get("success") or response.get("status"))
    decoded_url = str(response.get("decoded_url") or "").strip()
    if ok and decoded_url:
        return DecodeResult(original_url=original_url, decoded_url=decoded_url)
    message = str(response.get("message") or "Google News URL decode failed").strip()
    return DecodeResult(original_url=original_url, decoded_url=None, error=message)


def _run_coro(coro: Any) -> Any:
    """Run an async coroutine cleanly from sync or already-running event-loop threads."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class GoogleNewsURLDecoder:
    """Async HTTP/2 Google News link resolver with session reset and sub-batch retry."""

    def __init__(
        self,
        delay_sec: float = 0.25,
        timeout_sec: float = 6.0,
        max_retries: int = 1,
        decode_concurrency: int = 2,
        decode_fn: Callable[[str], dict[str, Any]] | None = None,
        batch_decode_fn: Callable[[list[str]], list[dict[str, Any]]] | None = None,
    ) -> None:
        self.delay_sec = max(0.0, delay_sec)
        self.timeout_sec = max(1.0, timeout_sec)
        self.max_retries = max(0, max_retries)
        self.decode_concurrency = max(1, decode_concurrency)
        self._custom_decode_fn = decode_fn
        self._custom_batch_fn = batch_decode_fn
        self._session: GoogleDecoder | None = None
        self._last_decode_monotonic: float | None = None

    def __enter__(self) -> GoogleNewsURLDecoder:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the persistent GoogleDecoder HTTP/2 session if opened."""
        if self._session is not None:
            self._session.close()
            self._session = None

    def _get_session(self) -> GoogleDecoder:
        if self._session is None:
            self._session = GoogleDecoder(timeout=self.timeout_sec)
        return self._session

    def _respect_rate_limit(self) -> None:
        if self.delay_sec <= 0 or self._last_decode_monotonic is None:
            return
        elapsed = time.monotonic() - self._last_decode_monotonic
        remaining = self.delay_sec - elapsed
        if remaining > 0:
            time.sleep(remaining)

    def _decode_one_raw(self, url: str) -> dict[str, Any]:
        if self._custom_decode_fn is not None:
            return self._custom_decode_fn(url)
        return self._get_session().decode_google_news_url(url, interval=None)

    def _decode_many_raw(self, urls: list[str], concurrency: int | None = None) -> list[dict[str, Any]]:
        if self._custom_batch_fn is not None:
            return self._custom_batch_fn(urls)
        interval = self.delay_sec if self.delay_sec > 0 else None
        workers = max(1, concurrency if concurrency is not None else self.decode_concurrency)

        async def _run_batch() -> list[dict[str, Any]]:
            async with GoogleDecoderAsync(timeout=self.timeout_sec) as async_decoder:
                return await async_decoder.decode_google_news_urls(
                    urls,
                    interval=interval,
                    concurrency=workers,
                )

        return _run_coro(_run_batch())

    def decode(self, url: str) -> DecodeResult:
        """Resolve one Google News link, resetting the HTTP/2 session before retries."""
        cleaned = url.strip()
        if not cleaned:
            return DecodeResult(original_url=url, decoded_url=None, error="Empty article link")
        if not is_google_news_url(cleaned):
            return DecodeResult(original_url=cleaned, decoded_url=cleaned)

        last_error = "Google News URL decode failed"
        for attempt in range(self.max_retries + 1):
            if attempt > 0:
                self.close()
                if self.delay_sec > 0:
                    time.sleep(min(4.0, self.delay_sec * (attempt + 1)))
            else:
                self._respect_rate_limit()

            try:
                response = self._decode_one_raw(cleaned)
                self._last_decode_monotonic = time.monotonic()
            except Exception as exc:  # noqa: BLE001
                self._last_decode_monotonic = time.monotonic()
                self.close()
                last_error = f"Decode exception: {exc}"
                continue

            parsed = _parse_decoder_response(cleaned, response)
            if parsed.decoded_url:
                return parsed
            last_error = parsed.error or last_error

        return DecodeResult(original_url=cleaned, decoded_url=None, error=last_error)

    def _retry_sub_batches(self, failed_urls: list[str], results: dict[str, DecodeResult]) -> list[str]:
        """Retry failed URLs in small sub-chunks so one bad link never stalls the chunk."""
        still_failed: list[str] = []
        sub_concurrency = min(2, self.decode_concurrency)
        for start in range(0, len(failed_urls), 5):
            sub_chunk = failed_urls[start : start + 5]
            try:
                sub_raw = self._decode_many_raw(sub_chunk, concurrency=sub_concurrency)
                if len(sub_raw) != len(sub_chunk):
                    still_failed.extend(sub_chunk)
                    continue
                for url, raw_item in zip(sub_chunk, sub_raw):
                    parsed = _parse_decoder_response(url, raw_item)
                    if parsed.decoded_url:
                        results[url] = parsed
                    else:
                        if url not in results:
                            results[url] = parsed
                        still_failed.append(url)
            except Exception:  # noqa: BLE001
                still_failed.extend(sub_chunk)
        return still_failed

    def decode_batch(self, urls: list[str]) -> dict[str, DecodeResult]:
        """Resolve a batch of links using async param fetches + batchexecute POST."""
        results: dict[str, DecodeResult] = {}
        google_urls: list[str] = []

        for raw in urls:
            cleaned = raw.strip()
            if not cleaned:
                results[raw] = DecodeResult(original_url=raw, decoded_url=None, error="Empty article link")
            elif not is_google_news_url(cleaned):
                results[raw] = DecodeResult(original_url=cleaned, decoded_url=cleaned)
            else:
                google_urls.append(cleaned)

        if not google_urls:
            return results

        # Fall back to per-URL decoding when a single-URL mock decode_fn was injected.
        if self._custom_decode_fn is not None and self._custom_batch_fn is None:
            for url in google_urls:
                results[url] = self.decode(url)
            return results

        failed_urls: list[str] = []
        try:
            raw_list = self._decode_many_raw(google_urls)
            self._last_decode_monotonic = time.monotonic()
            if len(raw_list) != len(google_urls):
                failed_urls = list(google_urls)
            else:
                for url, raw_item in zip(google_urls, raw_list):
                    parsed = _parse_decoder_response(url, raw_item)
                    results[url] = parsed
                    if not parsed.decoded_url:
                        failed_urls.append(url)
        except Exception:  # noqa: BLE001
            self.close()
            failed_urls = list(google_urls)

        if not failed_urls or self.max_retries <= 0:
            for url in failed_urls:
                results.setdefault(
                    url,
                    DecodeResult(original_url=url, decoded_url=None, error="Batch decode failed"),
                )
            return results

        self.close()
        if self._custom_batch_fn is None and self._custom_decode_fn is None and len(failed_urls) > 1:
            time.sleep(min(1.5, max(0.25, self.delay_sec)))
            remaining_failed = self._retry_sub_batches(failed_urls, results)
            # Sub-batch execution already completes the 1st retry pass; avoid a redundant 3rd cascade.
            if self.max_retries > 1:
                for url in remaining_failed:
                    retried = self.decode(url)
                    if retried.decoded_url or url not in results:
                        results[url] = retried
            return results

        for url in failed_urls:
            retried = self.decode(url)
            if retried.decoded_url or url not in results:
                results[url] = retried

        return results


class ArticleContentExtractor:
    """Pooled HTTP fetcher and Trafilatura boilerplate-removal text extractor."""

    def __init__(
        self,
        timeout_sec: float = 12.0,
        per_host_delay_sec: float = 0.5,
        max_retries: int = 1,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.timeout_sec = max(1.0, timeout_sec)
        self.per_host_delay_sec = max(0.0, per_host_delay_sec)
        self.max_retries = max(0, max_retries)
        self._injected_http_client = http_client
        self._owned_http_client: httpx.Client | None = None
        self._client_lock = threading.Lock()
        self._host_lock = threading.Lock()
        self._host_next_allowed: dict[str, float] = {}

    def __enter__(self) -> ArticleContentExtractor:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the shared connection-pooled httpx client if we created it."""
        with self._client_lock:
            if self._owned_http_client is not None:
                self._owned_http_client.close()
                self._owned_http_client = None

    def _get_client(self) -> httpx.Client:
        if self._injected_http_client is not None:
            return self._injected_http_client
        with self._client_lock:
            if self._owned_http_client is None:
                self._owned_http_client = httpx.Client(
                    timeout=self.timeout_sec,
                    follow_redirects=True,
                    http2=True,
                    limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
                )
            return self._owned_http_client

    def _wait_for_host_slot(self, url: str) -> None:
        if self.per_host_delay_sec <= 0:
            return
        host = _extract_host(url)
        if not host:
            return
        with self._host_lock:
            now = time.monotonic()
            scheduled = max(now, self._host_next_allowed.get(host, now))
            self._host_next_allowed[host] = scheduled + self.per_host_delay_sec
        wait_sec = scheduled - now
        if wait_sec > 0:
            time.sleep(wait_sec)

    def _fetch_html(self, url: str) -> tuple[int | None, str, str, str, str | None]:
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        client = self._get_client()
        last_net_err: str | None = None
        for attempt in range(self.max_retries + 1):
            if attempt > 0:
                time.sleep(min(2.0, 0.4 * attempt))
            try:
                response = client.get(
                    url,
                    headers=headers,
                    timeout=self.timeout_sec,
                    follow_redirects=True,
                )
                final_url = str(response.url) if response.url else url
                content_type = response.headers.get("content-type", "")
                if response.status_code in _RETRYABLE_HTTP_STATUSES and attempt < self.max_retries:
                    last_net_err = None
                    continue
                return response.status_code, final_url, content_type, response.text, None
            except httpx.RequestError as exc:
                last_net_err = f"Network error: {exc}"
        return None, url, "", "", last_net_err or "Network error fetching article"

    def extract(self, link: str, decode_result: DecodeResult) -> ExtractionResult:
        """Fetch decoded URL HTML and extract clean article body + metadata."""
        if not decode_result.decoded_url:
            return ExtractionResult(
                link=link,
                resolved_url=None,
                status="decode_failed",
                error=decode_result.error or "Failed to decode Google News URL",
            )

        target_url = decode_result.decoded_url
        self._wait_for_host_slot(target_url)
        status_code, final_url, content_type, html, net_err = self._fetch_html(target_url)

        if net_err is not None:
            return ExtractionResult(
                link=link,
                resolved_url=target_url,
                status="fetch_error",
                error=net_err,
            )

        if status_code in {401, 402, 403, 429}:
            return ExtractionResult(
                link=link,
                resolved_url=final_url,
                status="blocked_or_paywall",
                error=f"HTTP {status_code} access denied or rate limited",
            )

        if status_code is None or status_code >= 400:
            return ExtractionResult(
                link=link,
                resolved_url=final_url,
                status="fetch_error",
                error=f"HTTP {status_code} fetching article",
            )

        if not _is_html_content_type(content_type, html):
            return ExtractionResult(
                link=link,
                resolved_url=final_url,
                status="fetch_error",
                error=f"Non-HTML content-type: {content_type}",
            )

        try:
            doc = trafilatura.bare_extraction(
                html,
                url=final_url,
                include_comments=False,
                include_tables=False,
                favor_precision=True,
                with_metadata=True,
            )
            article_text, author, date = _read_trafilatura_fields(doc)
        except Exception as exc:  # noqa: BLE001
            return ExtractionResult(
                link=link,
                resolved_url=final_url,
                status="fetch_error",
                error=f"Extraction error: {exc}",
            )

        if len(article_text) < 150 and _has_block_marker(html):
            return ExtractionResult(
                link=link,
                resolved_url=final_url,
                status="blocked_or_paywall",
                error="Anti-bot or JavaScript challenge detected",
            )

        if not article_text:
            return ExtractionResult(
                link=link,
                resolved_url=final_url,
                status="empty",
                error="No extractable article body found",
            )

        return ExtractionResult(
            link=link,
            resolved_url=final_url,
            status="extracted",
            error=None,
            article_text=article_text,
            word_count=len(article_text.split()),
            extracted_author=author,
            extracted_date=date,
        )


def _apply_extraction_result(row: dict, res: ExtractionResult) -> dict:
    return {
        **row,
        "resolved_url": res.resolved_url or "",
        "extraction_status": res.status,
        "extraction_error": res.error or "",
        "extracted_author": res.extracted_author,
        "extracted_date": res.extracted_date,
        "word_count": res.word_count,
        "article_text": res.article_text,
    }


def _apply_skipped_limit(row: dict) -> dict:
    return {
        **row,
        "resolved_url": str(row.get("resolved_url") or ""),
        "extraction_status": "skipped_limit",
        "extraction_error": "",
        "extracted_author": str(row.get("extracted_author") or ""),
        "extracted_date": str(row.get("extracted_date") or ""),
        "word_count": int(row.get("word_count") or 0),
        "article_text": str(row.get("article_text") or ""),
    }


def extract_articles_batch(
    articles: list[dict],
    config: ExtractionConfig,
    decoder: GoogleNewsURLDecoder | None = None,
    extractor: ArticleContentExtractor | None = None,
    logger: logging.Logger | None = None,
) -> tuple[list[dict], dict[str, int]]:
    """Decode links in chunks and stream them into concurrent HTML extraction."""
    active_logger = logger or logging.getLogger("free_news")
    owns_decoder = decoder is None
    owns_extractor = extractor is None

    active_decoder = decoder or GoogleNewsURLDecoder(
        delay_sec=config.decode_delay_sec,
        timeout_sec=config.decode_timeout_sec,
        max_retries=config.decode_max_retries,
        decode_concurrency=config.decode_concurrency,
    )
    active_extractor = extractor or ArticleContentExtractor(
        timeout_sec=config.fetch_timeout_sec,
        per_host_delay_sec=config.per_host_delay_sec,
        max_retries=config.fetch_max_retries,
    )

    if not articles:
        return [], {"total": 0}

    to_process_indices: list[int] = []
    skipped_limit_indices: set[int] = set()
    for idx in range(len(articles)):
        if config.limit is not None and len(to_process_indices) >= config.limit:
            skipped_limit_indices.add(idx)
            continue
        to_process_indices.append(idx)

    unique_links: list[str] = []
    seen_links: set[str] = set()
    for idx in to_process_indices:
        link = str(articles[idx].get("link") or "").strip()
        if link not in seen_links:
            seen_links.add(link)
            unique_links.append(link)

    active_logger.info(
        "Starting streamed text extraction | total=%d | unique_links=%d | skipped_limit=%d | decode_batch=%d | workers=%d",
        len(articles),
        len(unique_links),
        len(skipped_limit_indices),
        config.decode_batch_size,
        config.concurrency,
    )

    extraction_cache: dict[str, ExtractionResult] = {}
    decode_cache: dict[str, DecodeResult] = {}

    try:
        if config.concurrency <= 1 or len(unique_links) <= 1:
            for start in range(0, len(unique_links), config.decode_batch_size):
                chunk = unique_links[start : start + config.decode_batch_size]
                chunk_decoded = active_decoder.decode_batch(chunk)
                decode_cache.update(chunk_decoded)
                for link in chunk:
                    extraction_cache[link] = active_extractor.extract(link, chunk_decoded[link])
            active_logger.info("Decoded & extracted %d/%d unique links.", len(unique_links), len(unique_links))
        else:
            with ThreadPoolExecutor(max_workers=config.concurrency) as pool:
                future_to_link: dict[Any, str] = {}
                decoded_so_far = 0
                for start in range(0, len(unique_links), config.decode_batch_size):
                    chunk = unique_links[start : start + config.decode_batch_size]
                    chunk_decoded = active_decoder.decode_batch(chunk)
                    decode_cache.update(chunk_decoded)
                    decoded_so_far += len(chunk)
                    active_logger.info("Decoded %d/%d unique links; queued crawl...", decoded_so_far, len(unique_links))
                    for link in chunk:
                        fut = pool.submit(active_extractor.extract, link, chunk_decoded[link])
                        future_to_link[fut] = link

                completed = 0
                for future in as_completed(future_to_link):
                    link = future_to_link[future]
                    try:
                        extraction_cache[link] = future.result()
                    except Exception as exc:  # noqa: BLE001
                        extraction_cache[link] = ExtractionResult(
                            link=link,
                            resolved_url=decode_cache[link].decoded_url,
                            status="fetch_error",
                            error=f"Worker error: {exc}",
                        )
                    completed += 1
                    if completed == len(unique_links) or completed % 25 == 0:
                        active_logger.info("Extracted content for %d/%d unique links...", completed, len(unique_links))
    finally:
        if owns_decoder:
            active_decoder.close()
        if owns_extractor:
            active_extractor.close()

    enriched: list[dict] = []
    counts: dict[str, int] = {
        "total": len(articles),
        "extracted": 0,
        "decode_failed": 0,
        "blocked_or_paywall": 0,
        "fetch_error": 0,
        "empty": 0,
        "skipped_limit": 0,
    }

    for idx, row in enumerate(articles):
        if idx in skipped_limit_indices:
            updated = _apply_skipped_limit(row)
            counts["skipped_limit"] += 1
        else:
            link = str(row.get("link") or "").strip()
            result = extraction_cache[link]
            updated = _apply_extraction_result(row, result)
            counts[result.status] = counts.get(result.status, 0) + 1

        if not config.only_extracted or updated["extraction_status"] == "extracted":
            enriched.append(updated)

    active_logger.info("Finished text extraction | summary=%s", counts)
    return enriched, counts
