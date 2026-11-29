"""Pure AI nation relevance filter (zero hardcoded heuristics)."""

from __future__ import annotations

import logging
import time
from typing import Any
from urllib.parse import urlparse

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from free_news.config import CountrySpec


class ArticleFilterDecision(BaseModel):
    """Single article classification verdict returned by the local LLM."""

    index: int = Field(description="0-based index of the article within the current batch")
    belongs_to_nation: bool = Field(
        description="True only if the article concerns or is published for the target nation"
    )
    reason: str = Field(default="", description="Optional terse 1-3 word reason")


class BatchFilterResponse(BaseModel):
    """Structured batch output containing one verdict per article index."""

    decisions: list[ArticleFilterDecision]


def _extract_domain(source_url: str) -> str:
    if not source_url:
        return ""
    return urlparse(source_url).netloc.lower().split(":")[0].removeprefix("www.")


def _bind_structured_filter(llm: Any, method: str = "json_schema") -> Any:
    try:
        return llm.with_structured_output(BatchFilterResponse, method=method)
    except TypeError:
        return llm.with_structured_output(BatchFilterResponse)


def _build_filter_messages(
    batch: list[dict],
    country: CountrySpec,
    category: str,
) -> list[Any]:
    schema_example = '{"decisions": [{"index": 0, "belongs_to_nation": true, "reason": "Indian news"}]}'
    system_prompt = (
        "You are an accurate geographic news relevance classifier.\n"
        f"Target nation: '{country.display_name}' ({country.code}).\n\n"
        "Rules:\n"
        f"- belongs_to_nation = true when the headline concerns '{country.display_name}', its economy, "
        f"government, regulators, companies, people, or is published by a '{country.display_name}' outlet "
        "for its domestic audience.\n"
        f"- belongs_to_nation = false when the story is clearly about another country's domestic affairs, "
        f"generic global news unrelated to '{country.display_name}', or foreign ticker/quote pages.\n"
        f"- Return one decision for EVERY index 0..{len(batch) - 1}, using an ultra-terse 1-3 word reason.\n\n"
        "Respond ONLY with valid JSON matching this schema:\n"
        f"{schema_example}"
    )
    lines = []
    for idx, item in enumerate(batch):
        domain = _extract_domain(str(item.get("source_url", "")))
        source_name = str(item.get("source", "")).strip() or "Unknown"
        domain_part = f" | domain={domain}" if domain else ""
        lines.append(f"Item {idx}: title={item['title']!r} | source={source_name!r}{domain_part}")

    user_prompt = (
        f"Classify these {len(batch)} articles for nation='{country.display_name}' (category='{category}'):\n"
        + "\n".join(lines)
    )
    return [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]


def _annotate_record(
    record: dict,
    belongs_to_nation: bool,
    reason: str,
) -> dict:
    nation_ok = bool(belongs_to_nation)
    return {
        **record,
        "approval_status": "approved" if nation_ok else "not_approved",
        "belongs_to_nation": nation_ok,
        "filter_reason": reason.strip() or ("Approved" if nation_ok else "Rejected"),
    }


def is_transport_error(exc: Exception) -> bool:
    """Return True when an exception indicates a network/transport failure rather than bad model output."""
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return True
    module = type(exc).__module__
    name = type(exc).__name__.lower()
    if module.startswith(("httpx", "httpcore", "urllib", "socket")):
        return True
    return any(token in name for token in ("timeout", "connect", "network", "protocol"))


class ArticleRelevanceFilter:
    """Batched LLM filter classifying articles by target nation and category."""

    _MIN_SPLIT_BATCH_SIZE = 4

    def __init__(
        self,
        llm: Any,
        batch_size: int = 20,
        logger: logging.Logger | None = None,
        transport_retries: int = 2,
        transport_retry_delay_sec: float = 2.5,
    ) -> None:
        self._structured_llm = _bind_structured_filter(llm, method="json_schema")
        self._fallback_llm = _bind_structured_filter(llm, method="function_calling")
        self.batch_size = max(1, batch_size)
        self.transport_retries = max(0, transport_retries)
        self.transport_retry_delay_sec = max(0.0, transport_retry_delay_sec)
        self._logger = logger or logging.getLogger("free_news")

    def _invoke_with_transport_retry(
        self,
        runner: Any,
        method_name: str,
        messages: list[Any],
        country: CountrySpec,
    ) -> Any:
        for t_attempt in range(self.transport_retries + 1):
            if t_attempt > 0 and self.transport_retry_delay_sec > 0:
                time.sleep(min(8.0, self.transport_retry_delay_sec * t_attempt))
            try:
                return runner.invoke(messages)
            except Exception as exc:  # noqa: BLE001
                if not is_transport_error(exc):
                    raise
                self._logger.warning(
                    "[%s] AI filter transport error (%s, try %d/%d): %s",
                    country.code,
                    method_name,
                    t_attempt + 1,
                    self.transport_retries + 1,
                    exc,
                )
                if t_attempt >= self.transport_retries:
                    raise RuntimeError(f"AI filter transport error: {exc}") from exc
        raise RuntimeError("AI filter transport error")

    def _invoke_batch(
        self,
        batch: list[dict],
        country: CountrySpec,
        category: str,
    ) -> dict[int, ArticleFilterDecision]:
        messages = _build_filter_messages(batch=batch, country=country, category=category)
        last_error: Exception | None = None

        runners = [
            ("json_schema", self._structured_llm),
            ("function_calling", self._fallback_llm),
        ]
        for attempt, (method_name, runner) in enumerate(runners, start=1):
            try:
                raw_response = self._invoke_with_transport_retry(
                    runner=runner,
                    method_name=method_name,
                    messages=messages,
                    country=country,
                )
                parsed = (
                    raw_response
                    if isinstance(raw_response, BatchFilterResponse)
                    else BatchFilterResponse.model_validate(raw_response)
                )
                return {d.index: d for d in parsed.decisions}
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if is_transport_error(exc.__cause__ or exc):
                    raise
                self._logger.warning(
                    "[%s] AI filter batch invoke (%s) failed (attempt %d/2): %s",
                    country.code,
                    method_name,
                    attempt,
                    exc,
                )

        raise RuntimeError(f"AI filter batch failed after retry: {last_error}")

    def _classify_chunk(
        self,
        chunk: list[dict],
        country: CountrySpec,
        category: str,
    ) -> tuple[list[dict], list[dict]]:
        try:
            verdict_map = self._invoke_batch(batch=chunk, country=country, category=category)
        except Exception as exc:  # noqa: BLE001
            if len(chunk) >= self._MIN_SPLIT_BATCH_SIZE and not is_transport_error(exc.__cause__ or exc):
                mid = len(chunk) // 2
                self._logger.warning(
                    "[%s] Splitting %d-item filter batch into %d + %d sub-batches after parse error.",
                    country.code,
                    len(chunk),
                    mid,
                    len(chunk) - mid,
                )
                left_app, left_rej = self._classify_chunk(chunk[:mid], country=country, category=category)
                right_app, right_rej = self._classify_chunk(chunk[mid:], country=country, category=category)
                return [*left_app, *right_app], [*left_rej, *right_rej]

            error_reason = f"filter_error: {exc}"
            rejected_all = [
                _annotate_record(
                    record=record,
                    belongs_to_nation=False,
                    reason=error_reason,
                )
                for record in chunk
            ]
            return [], rejected_all

        approved: list[dict] = []
        rejected: list[dict] = []
        for idx, record in enumerate(chunk):
            decision = verdict_map.get(idx)
            if decision is None:
                rejected.append(
                    _annotate_record(
                        record=record,
                        belongs_to_nation=False,
                        reason="missing_model_verdict",
                    )
                )
                continue

            annotated = _annotate_record(
                record=record,
                belongs_to_nation=decision.belongs_to_nation,
                reason=decision.reason,
            )
            if annotated["approval_status"] == "approved":
                approved.append(annotated)
            else:
                rejected.append(annotated)

        return approved, rejected

    def classify_articles(
        self,
        candidates: list[dict],
        country: CountrySpec,
        category: str = "General",
    ) -> tuple[list[dict], list[dict]]:
        """Classify candidate records and return (approved_records, rejected_records)."""
        approved: list[dict] = []
        rejected: list[dict] = []
        total_batches = (len(candidates) + self.batch_size - 1) // self.batch_size

        for batch_idx, start in enumerate(range(0, len(candidates), self.batch_size), start=1):
            batch = candidates[start : start + self.batch_size]
            batch_approved, batch_rejected = self._classify_chunk(
                chunk=batch,
                country=country,
                category=category,
            )
            approved.extend(batch_approved)
            rejected.extend(batch_rejected)
            self._logger.info(
                "[%s] Filter batch %d/%d (%d items) -> approved=%d rejected=%d",
                country.code,
                batch_idx,
                total_batches,
                len(batch),
                len(batch_approved),
                len(batch_rejected),
            )

        return approved, rejected
