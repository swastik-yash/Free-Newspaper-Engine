"""Gemini-powered priority cluster summarization with clean academic superscript citations."""

from __future__ import annotations

import logging
import os
import re
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from free_news.config import COUNTRY_SPECS, SummarizerConfig


_CITE_BRACKET_RE = re.compile(
    r"\[((?:(?:ref(?:_id)?[\s_-]*)?\d+)(?:\s*,\s*(?:(?:ref(?:_id)?[\s_-]*)?\d+))*)\]",
    re.IGNORECASE,
)
_CITE_GROUP_RE = re.compile(
    r"\s*(?:\[(?:(?:ref(?:_id)?[\s_-]*)?\d+)(?:\s*,\s*(?:(?:ref(?:_id)?[\s_-]*)?\d+))*\]\s*)+",
    re.IGNORECASE,
)
_CODE_TO_DISPLAY: dict[str, str] = {spec.code: spec.display_name for spec in COUNTRY_SPECS.values()}


class ClusterCategorySummary(BaseModel):
    """Gemini structured summary for one HDBSCAN topic cluster or Miscellaneous."""

    cluster_id: int = Field(description="Exact numeric cluster_id from input (-1 for Miscellaneous)")
    category_title: str = Field(description="Concise descriptive topic title for this category")
    article_count: int = Field(description="Number of extracted articles in this category")
    summary: str = Field(
        description=(
            "Detailed multi-sentence paragraph explaining what happened across these articles, "
            "including key entities, figures, policies, and context, with inline [ref_id] citations"
        )
    )
    key_points: list[str] = Field(
        default_factory=list,
        description="3 to 5 detailed bullet points capturing concrete developments with inline [ref_id] citations",
    )


class BriefingSummary(BaseModel):
    """Structured response schema returned by Gemini for one batch of clusters."""

    overview: str = Field(
        description="3 to 5 sentence executive overview prioritizing the largest stories, with inline [ref_id] citations"
    )
    categories: list[ClusterCategorySummary] = Field(default_factory=list)


@dataclass(frozen=True)
class ReferenceEntry:
    """Deterministic article reference record mapped from [ref_id]."""

    ref_id: int
    title: str
    source: str
    url: str


@dataclass(frozen=True)
class CitedReference:
    """Re-indexed citation entry strictly matching superscript numbers used in prose."""

    cite_num: int
    title: str
    source: str
    url: str


@dataclass(frozen=True)
class ClusterGroup:
    """Priority-ordered cluster bucket of extracted articles."""

    cluster_id: int
    is_misc: bool
    keywords: str
    items: list[tuple[int, dict]]


@dataclass(frozen=True)
class SummarizationResult:
    """Complete rendered briefing + cited references + status metadata."""

    status: str
    model: str
    calls_made: int
    extracted_articles_used: int
    cluster_count: int
    misc_count: int
    overview: str
    categories: list[ClusterCategorySummary]
    references: list[CitedReference]
    markdown: str
    error: str | None = None


def summary_path_for_csv(csv_path: Path) -> Path:
    """Return the companion Markdown summary path for an output CSV."""
    return csv_path.with_name(f"{csv_path.stem}_summary.md")


def _possessive(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        return "Global"
    return f"{cleaned}'" if cleaned.lower().endswith("s") else f"{cleaned}'s"


def _format_topic_label(raw_topic: str) -> str:
    cleaned = " ".join(raw_topic.strip().split())
    if not cleaned:
        return "General"
    if cleaned.lower() == "ai":
        return "AI"
    return " ".join(word.capitalize() for word in cleaned.split())


def infer_briefing_title(
    rows: list[dict],
    country_label: str | None = None,
    topic_label: str | None = None,
) -> str:
    """Build '# Latest <Country's> <Topic> News' headline from args or dataset rows."""
    if country_label and country_label.strip():
        resolved_country = country_label.strip()
    else:
        seen_names: list[str] = []
        for row in rows:
            code = str(row.get("country") or "").strip().upper()
            if not code:
                continue
            display = _CODE_TO_DISPLAY.get(code, code)
            if display not in seen_names:
                seen_names.append(display)
        if not seen_names:
            resolved_country = "India"
        elif len(seen_names) == 1:
            resolved_country = seen_names[0]
        else:
            resolved_country = " & ".join(seen_names)

    if topic_label and topic_label.strip():
        resolved_topic = _format_topic_label(topic_label)
    else:
        raw_genre = next((str(r.get("genre") or "").strip() for r in rows if r.get("genre")), "")
        resolved_topic = _format_topic_label(raw_genre)

    return f"Latest {_possessive(resolved_country)} {resolved_topic} News"


def _escape_md_link_text(text: str) -> str:
    return text.replace("[", "\\[").replace("]", "\\]")


def _escape_prose_angles(text: str) -> str:
    return text.replace("<", "&lt;").replace(">", "&gt;")


def group_articles_for_summary(
    rows: list[dict],
) -> tuple[list[ClusterGroup], dict[int, ReferenceEntry]]:
    """Filter strictly to extracted articles, sort non-noise chunks by size desc, and append noise as Miscellaneous."""
    extracted_rows = [
        row
        for row in rows
        if str(row.get("extraction_status") or "").strip() == "extracted"
        and str(row.get("article_text") or "").strip()
    ]
    if not extracted_rows:
        return [], {}

    clusters: dict[int, list[dict]] = defaultdict(list)
    noise_rows: list[dict] = []

    for row in extracted_rows:
        raw_cid = row.get("cluster_id")
        try:
            cid = int(str(raw_cid).strip()) if raw_cid not in (None, "") else -1
        except ValueError:
            cid = -1
        if cid < 0:
            noise_rows.append(row)
        else:
            clusters[cid].append(row)

    sorted_clusters = sorted(clusters.items(), key=lambda kv: (-len(kv[1]), kv[0]))

    groups: list[ClusterGroup] = []
    ref_registry: dict[int, ReferenceEntry] = {}
    next_ref_id = 1

    for cid, items in sorted_clusters:
        numbered_items: list[tuple[int, dict]] = []
        keywords = ""
        for item in items:
            if not keywords:
                keywords = str(item.get("cluster_keywords") or "").strip()
            ref_id = next_ref_id
            next_ref_id += 1
            url = str(item.get("resolved_url") or item.get("link") or "").strip()
            ref_registry[ref_id] = ReferenceEntry(
                ref_id=ref_id,
                title=str(item.get("title") or "Untitled").strip(),
                source=str(item.get("source") or "Unknown").strip(),
                url=url,
            )
            numbered_items.append((ref_id, item))
        groups.append(
            ClusterGroup(cluster_id=cid, is_misc=False, keywords=keywords, items=numbered_items)
        )

    if noise_rows:
        numbered_noise: list[tuple[int, dict]] = []
        for item in noise_rows:
            ref_id = next_ref_id
            next_ref_id += 1
            url = str(item.get("resolved_url") or item.get("link") or "").strip()
            ref_registry[ref_id] = ReferenceEntry(
                ref_id=ref_id,
                title=str(item.get("title") or "Untitled").strip(),
                source=str(item.get("source") or "Unknown").strip(),
                url=url,
            )
            numbered_noise.append((ref_id, item))
        groups.append(
            ClusterGroup(cluster_id=-1, is_misc=True, keywords="miscellaneous", items=numbered_noise)
        )

    return groups, ref_registry


def _format_group_prompt_block(group: ClusterGroup, max_chars_per_article: int) -> str:
    label = (
        "Miscellaneous (Unclustered / Noise articles — place strictly at the end)"
        if group.is_misc
        else f"Cluster {group.cluster_id}"
    )
    header = (
        f"=== {label} | priority_articles={len(group.items)} | "
        f"topic_keywords={group.keywords or 'general'} ==="
    )
    lines = [header]
    for ref_id, item in group.items:
        title = str(item.get("title") or "Untitled").strip()
        source = str(item.get("source") or "Unknown").strip()
        published = str(item.get("published_at") or "").strip()
        body = " ".join(str(item.get("article_text") or "").split())[:max_chars_per_article]
        lines.append(
            f"[Ref {ref_id}] Title: {title} | Source: {source} | Date: {published}\n"
            f"Excerpt: {body}"
        )
    return "\n".join(lines)


def _chunk_groups_for_requests(
    groups: list[ClusterGroup],
    config: SummarizerConfig,
) -> list[list[ClusterGroup]]:
    """Pack priority-sorted groups into minimal free-tier API requests bounded by max_chars_per_request."""
    if not groups:
        return []

    batches: list[list[ClusterGroup]] = []
    current_batch: list[ClusterGroup] = []
    current_chars = 0

    for group in groups:
        block = _format_group_prompt_block(group, max_chars_per_article=config.max_chars_per_article)
        block_len = len(block)
        if current_batch and current_chars + block_len > config.max_chars_per_request:
            batches.append(current_batch)
            current_batch = [group]
            current_chars = block_len
        else:
            current_batch.append(group)
            current_chars += block_len

    if current_batch:
        batches.append(current_batch)
    return batches


def _build_gemini_prompt(batch: list[ClusterGroup], max_chars_per_article: int) -> str:
    blocks = "\n\n".join(
        _format_group_prompt_block(group, max_chars_per_article=max_chars_per_article)
        for group in batch
    )
    return (
        "You are a senior news research analyst producing a thorough, detailed intelligence briefing.\n"
        "You are given clusters of extracted news articles ordered from HIGHEST priority "
        "(most articles) to LOWEST priority, with unclustered noise stories at the end in Miscellaneous.\n\n"
        "Instructions:\n"
        "1. Preserve the EXACT cluster order and exact cluster_id for every group provided.\n"
        "2. For every cluster_id >= 0, create a clear descriptive `category_title` explaining the theme; "
        "for cluster_id == -1, set `category_title` strictly to 'Miscellaneous'.\n"
        "3. Provide substantive detail grounded strictly in the excerpts: write a 3-5 sentence Executive Overview, "
        "4-6 detailed sentences in `summary` for large clusters (>= 5 articles), 3-5 detailed sentences for smaller clusters, "
        "and 3-5 concrete `key_points` bullets per category naming specific companies, officials, rupees/dollar figures, percentages, policies, and timelines.\n"
        "4. Cite supporting articles inline right after every factual claim using the exact numeric bracket IDs "
        "from each item's `[Ref N]` label, such as `[1]` or `[1][3]` (e.g., 'India approved packaging fabs in Gujarat [1][3].'). "
        "Write ONLY numeric IDs like `[12]` (never write `[ref_id_12]`) and use ONLY numbers present in the input.\n"
        "5. In Miscellaneous, synthesize every notable standalone development thoroughly across 3-5 sentences plus bullet points citing each story.\n\n"
        f"{blocks}"
    )


def _is_retryable_gemini_error(exc: Exception) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    return any(
        token in text
        for token in (
            "429",
            "500",
            "502",
            "503",
            "504",
            "resource_exhausted",
            "rate limit",
            "quota",
            "timeout",
            "unavailable",
            "connection",
        )
    )


def _rewrite_citations(
    text: str,
    ref_registry: dict[int, ReferenceEntry],
    raw_to_cite: dict[int, int],
    ordered_refs: list[CitedReference],
) -> str:
    """Replace [ref_id] groups with comma-separated pure superscript IDs (e.g. <sup>1,3,4</sup>) without hyperlinks."""

    def _replace_group(match: re.Match[str]) -> str:
        raw_nums = [int(tok) for tok in re.findall(r"\d+", match.group(0))]
        had_trailing_space = match.group(0)[-1].isspace()
        next_char = text[match.end() : match.end() + 1]
        needs_space_after = had_trailing_space and bool(next_char) and next_char not in ".,;:!?)'\""

        group_cites: list[int] = []
        for ref_id in raw_nums:
            entry = ref_registry.get(ref_id)
            if entry is None:
                continue
            cite_num = raw_to_cite.get(ref_id)
            if cite_num is None:
                cite_num = len(ordered_refs) + 1
                raw_to_cite[ref_id] = cite_num
                ordered_refs.append(
                    CitedReference(
                        cite_num=cite_num,
                        title=entry.title,
                        source=entry.source,
                        url=entry.url,
                    )
                )
            if cite_num not in group_cites:
                group_cites.append(cite_num)

        if not group_cites:
            return " " if (match.group(0)[0].isspace() and needs_space_after) else ""
        joined = ",".join(str(n) for n in group_cites)
        suffix = " " if needs_space_after else ""
        return f"<sup>{joined}</sup>{suffix}"

    cleaned = _CITE_GROUP_RE.sub(_replace_group, text)
    return re.sub(r"\s+([.,;:])", r"\1", cleaned).strip()


def _normalize_and_index_summary(
    groups: list[ClusterGroup],
    raw_categories_by_id: dict[int, ClusterCategorySummary],
    overviews: list[str],
    ref_registry: dict[int, ReferenceEntry],
) -> tuple[str, list[ClusterCategorySummary], list[CitedReference]]:
    """Order categories strictly (largest cluster -> smallest -> Miscellaneous) and re-index [1..K]."""
    raw_to_cite: dict[int, int] = {}
    ordered_refs: list[CitedReference] = []

    combined_overview = _escape_prose_angles(
        " ".join(part.strip() for part in overviews if part and part.strip())
    )
    indexed_overview = _rewrite_citations(
        combined_overview,
        ref_registry=ref_registry,
        raw_to_cite=raw_to_cite,
        ordered_refs=ordered_refs,
    )

    ordered_categories: list[ClusterCategorySummary] = []
    for group in groups:
        cat = raw_categories_by_id.get(group.cluster_id)
        if cat is None:
            fallback_refs = "".join(f"[{ref_id}]" for ref_id, _ in group.items[:4])
            fallback_title = "Miscellaneous" if group.is_misc else (group.keywords or f"Topic {group.cluster_id}")
            cat = ClusterCategorySummary(
                cluster_id=group.cluster_id,
                category_title=fallback_title,
                article_count=len(group.items),
                summary=f"Covers {len(group.items)} extracted articles in this topic {fallback_refs}.",
                key_points=[
                    f"{str(item.get('title') or 'Untitled').strip()} [{ref_id}]"
                    for ref_id, item in group.items[:5]
                ],
            )

        raw_title = (
            "Miscellaneous"
            if group.is_misc
            else (cat.category_title.strip() or group.keywords or f"Topic {group.cluster_id}")
        )
        title = _escape_prose_angles(raw_title)
        raw_summary = cat.summary
        if not _CITE_BRACKET_RE.search(raw_summary) and not any(_CITE_BRACKET_RE.search(p) for p in cat.key_points):
            default_refs = "".join(f"[{ref_id}]" for ref_id, _ in group.items[:4])
            raw_summary = f"{raw_summary.rstrip()} {default_refs}".strip()

        rewritten_summary = _rewrite_citations(
            _escape_prose_angles(raw_summary),
            ref_registry=ref_registry,
            raw_to_cite=raw_to_cite,
            ordered_refs=ordered_refs,
        )
        rewritten_points = [
            _rewrite_citations(
                _escape_prose_angles(pt),
                ref_registry=ref_registry,
                raw_to_cite=raw_to_cite,
                ordered_refs=ordered_refs,
            )
            for pt in cat.key_points
            if pt and pt.strip()
        ]
        ordered_categories.append(
            ClusterCategorySummary(
                cluster_id=group.cluster_id,
                category_title=title,
                article_count=len(group.items),
                summary=rewritten_summary,
                key_points=rewritten_points,
            )
        )

    return indexed_overview, ordered_categories, ordered_refs


def render_summary_markdown(
    title: str,
    overview: str,
    categories: list[ClusterCategorySummary],
    references: list[CitedReference],
    model: str,
) -> str:
    """Render detailed priority-ordered briefing with non-hyperlinked inline superscripts and References list."""
    lines: list[str] = [
        f"# {title}",
        "",
        f"*Generated by `{model}` · Priority-ordered by cluster size (noise placed under Miscellaneous).*",
        "",
    ]
    if overview:
        lines.extend(["## Executive Overview", "", overview, ""])

    for idx, cat in enumerate(categories, start=1):
        heading = (
            f"## Miscellaneous ({cat.article_count} articles)"
            if cat.cluster_id < 0
            else f"## {idx}. {cat.category_title} ({cat.article_count} articles)"
        )
        lines.extend([heading, "", cat.summary, ""])
        for pt in cat.key_points:
            lines.append(f"- {pt}")
        if cat.key_points:
            lines.append("")

    if references:
        lines.extend(["---", "", "## References", ""])
        for ref in references:
            safe_title = _escape_md_link_text(ref.title)
            safe_source = ref.source
            if ref.url:
                lines.append(f"- <sup>{ref.cite_num}</sup> [{safe_title}]({ref.url}) — *{safe_source}*")
            else:
                lines.append(f"- <sup>{ref.cite_num}</sup> {safe_title} — *{safe_source}*")
        lines.append("")

    return "\n".join(lines)


def write_summary_markdown(markdown: str, output_path: Path) -> Path:
    """Write rendered research briefing Markdown to disk."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(markdown, encoding="utf-8")
    return output_path


def _create_default_gemini_client(api_key: str) -> Any:
    from google import genai

    return genai.Client(api_key=api_key)


def _extract_parsed_summary(response: Any) -> BriefingSummary:
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, BriefingSummary):
        return parsed
    if parsed is not None:
        return BriefingSummary.model_validate(parsed)
    text = getattr(response, "text", None)
    if text:
        return BriefingSummary.model_validate_json(text)
    raise ValueError("Empty response returned from Gemini summarizer")


class GeminiNewsSummarizer:
    """Free-tier friendly Gemini cluster summarizer with research-paper citations."""

    def __init__(
        self,
        config: SummarizerConfig | None = None,
        client: Any | None = None,
        api_key: str | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.config = config or SummarizerConfig()
        self._injected_client = client
        self._explicit_api_key = api_key
        self._logger = logger or logging.getLogger("free_news")

    def _get_client(self) -> Any:
        if self._injected_client is not None:
            return self._injected_client
        load_dotenv(override=False)
        resolved_key = self._explicit_api_key or os.environ.get("GEMINI_API_KEY", "").strip()
        if not resolved_key:
            raise RuntimeError(
                "GEMINI_API_KEY not found. Add GEMINI_API_KEY to .env or environment variables."
            )
        return _create_default_gemini_client(resolved_key)

    def _invoke_gemini(self, client: Any, prompt: str) -> BriefingSummary:
        from google.genai import types

        gen_config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=BriefingSummary,
            temperature=self.config.temperature,
        )
        max_attempts = self.config.max_retries + 1
        last_exc: Exception | None = None
        for attempt in range(max_attempts):
            if attempt > 0 and self.config.retry_delay_sec > 0:
                delay = min(60.0, self.config.retry_delay_sec * (2 ** (attempt - 1)))
                time.sleep(delay)
            try:
                response = client.models.generate_content(
                    model=self.config.model,
                    contents=prompt,
                    config=gen_config,
                )
                return _extract_parsed_summary(response)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if not _is_retryable_gemini_error(exc) or attempt >= self.config.max_retries:
                    raise
                self._logger.warning(
                    "Gemini rate/transport retry (%d/%d) for model=%s: %s",
                    attempt + 1,
                    max_attempts,
                    self.config.model,
                    exc,
                )
        raise RuntimeError(f"Gemini summarization failed: {last_exc}")

    def summarize(
        self,
        rows: list[dict],
        *,
        country_label: str | None = None,
        topic_label: str | None = None,
    ) -> SummarizationResult:
        """Group extracted articles by cluster priority, summarize via Gemini, and format citations."""
        groups, ref_registry = group_articles_for_summary(rows)
        if not groups:
            return SummarizationResult(
                status="skipped_no_extracted",
                model=self.config.model,
                calls_made=0,
                extracted_articles_used=0,
                cluster_count=0,
                misc_count=0,
                overview="",
                categories=[],
                references=[],
                markdown="",
            )

        misc_count = sum(len(g.items) for g in groups if g.is_misc)
        cluster_count = sum(1 for g in groups if not g.is_misc)
        extracted_count = sum(len(g.items) for g in groups)
        briefing_title = infer_briefing_title(
            rows,
            country_label=country_label,
            topic_label=topic_label,
        )

        try:
            client = self._get_client()
            batches = _chunk_groups_for_requests(groups, self.config)
            raw_categories_by_id: dict[int, ClusterCategorySummary] = {}
            overviews: list[str] = []

            for batch_idx, batch in enumerate(batches, start=1):
                if batch_idx > 1 and self.config.retry_delay_sec > 0:
                    time.sleep(min(4.0, self.config.retry_delay_sec / 2.0))
                prompt = _build_gemini_prompt(batch, max_chars_per_article=self.config.max_chars_per_article)
                parsed = self._invoke_gemini(client=client, prompt=prompt)
                if parsed.overview.strip():
                    overviews.append(parsed.overview.strip())
                for cat in parsed.categories:
                    raw_categories_by_id[cat.cluster_id] = cat
                self._logger.info(
                    "Gemini summary batch %d/%d complete (%d cluster groups) using model='%s'",
                    batch_idx,
                    len(batches),
                    len(batch),
                    self.config.model,
                )

            overview, ordered_categories, ordered_refs = _normalize_and_index_summary(
                groups=groups,
                raw_categories_by_id=raw_categories_by_id,
                overviews=overviews,
                ref_registry=ref_registry,
            )
            markdown = render_summary_markdown(
                title=briefing_title,
                overview=overview,
                categories=ordered_categories,
                references=ordered_refs,
                model=self.config.model,
            )
            return SummarizationResult(
                status="summarized",
                model=self.config.model,
                calls_made=len(batches),
                extracted_articles_used=extracted_count,
                cluster_count=cluster_count,
                misc_count=misc_count,
                overview=overview,
                categories=ordered_categories,
                references=ordered_refs,
                markdown=markdown,
            )
        except Exception as exc:  # noqa: BLE001
            self._logger.warning("Gemini summarization failed gracefully (%s): %s", type(exc).__name__, exc)
            return SummarizationResult(
                status="summarize_error",
                model=self.config.model,
                calls_made=0,
                extracted_articles_used=extracted_count,
                cluster_count=cluster_count,
                misc_count=misc_count,
                overview="",
                categories=[],
                references=[],
                markdown="",
                error=str(exc),
            )
