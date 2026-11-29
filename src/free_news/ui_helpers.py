"""Pure-Python helpers for the Streamlit news workbench UI."""

from __future__ import annotations

import csv
import logging
import threading
from pathlib import Path
from typing import Any

from free_news.config import (
    COUNTRY_SPECS,
    FIXED_CATEGORIES,
    ClusteringConfig,
    ExtractionConfig,
    RunConfig,
    SummarizerConfig,
)
from free_news.newspaper import chronicle_path_for_csv, render_chronicle_from_summary_file
from free_news.summarizer import summary_path_for_csv


DEFAULT_TIME_WINDOWS: tuple[str, ...] = (
    "6 hours ago",
    "1 day ago",
    "2 days ago",
    "7 days ago",
    "14 days ago",
    "30 days ago",
)

DEFAULT_EMBED_MODELS: tuple[str, ...] = ("nomic-embed-text", "bge-m3")
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


def get_country_choices() -> list[str]:
    """Return Proper Noun country names for multi-select UI with 'India' first."""
    priority = ["India", "USA", "United Kingdom", "Australia", "Canada"]
    all_names = [spec.display_name for spec in COUNTRY_SPECS.values()]
    extras = sorted(name for name in all_names if name not in priority)
    return [*[p for p in priority if p in all_names], *extras]


def list_saved_csvs(output_dir: Path) -> list[Path]:
    """Return saved news CSV files ordered newest-modified first."""
    if not output_dir.exists() or not output_dir.is_dir():
        return []
    files = [p for p in output_dir.glob("news_*.csv") if p.is_file()]
    return sorted(files, key=lambda path: path.stat().st_mtime, reverse=True)


def load_csv_rows(csv_path: Path) -> list[dict[str, str]]:
    """Read a UTF-8 BOM pipeline output CSV safely into a list of row dicts."""
    if not csv_path.exists() or not csv_path.is_file():
        return []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def summarize_clusters(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Aggregate HDBSCAN cluster metadata for selector pills and metrics."""
    grouped: dict[int, dict[str, Any]] = {}
    noise_count = 0
    for row in rows:
        raw_cid = str(row.get("cluster_id") or "").strip()
        try:
            cid = int(raw_cid)
        except ValueError:
            cid = -1
        if cid < 0:
            noise_count += 1
            continue
        entry = grouped.setdefault(
            cid,
            {
                "key": str(cid),
                "cluster_id": cid,
                "keywords": str(row.get("cluster_keywords") or "").strip(),
                "count": 0,
            },
        )
        entry["count"] += 1
        if not entry["keywords"]:
            entry["keywords"] = str(row.get("cluster_keywords") or "").strip()

    options: list[dict[str, Any]] = [
        {"key": "all", "label": f"All articles ({len(rows)})", "count": len(rows)}
    ]
    sorted_clusters = sorted(grouped.values(), key=lambda item: (-item["count"], item["cluster_id"]))
    for entry in sorted_clusters:
        kw = entry["keywords"] or "unlabeled"
        options.append(
            {
                "key": entry["key"],
                "cluster_id": entry["cluster_id"],
                "keywords": kw,
                "count": entry["count"],
                "label": f"Cluster {entry['cluster_id']}: {kw} ({entry['count']})",
            }
        )
    if noise_count > 0:
        options.append({"key": "noise", "label": f"Unclustered / Noise ({noise_count})", "count": noise_count})
    return options


def filter_rows(
    rows: list[dict[str, str]],
    cluster_key: str = "all",
    query_text: str = "",
    only_extracted: bool = False,
) -> list[dict[str, str]]:
    """Filter loaded CSV rows by cluster selection, text query, and extraction status."""
    needle = query_text.strip().lower()
    filtered: list[dict[str, str]] = []
    for row in rows:
        if only_extracted and str(row.get("extraction_status") or "").strip() != "extracted":
            continue

        raw_cid = str(row.get("cluster_id") or "").strip()
        try:
            cid = int(raw_cid)
        except ValueError:
            cid = -1

        if cluster_key == "noise":
            if cid >= 0:
                continue
        elif cluster_key != "all":
            if str(cid) != str(cluster_key):
                continue

        if needle:
            haystack = " ".join(
                str(row.get(field) or "")
                for field in ("title", "source", "search_tag", "cluster_keywords", "article_text", "filter_reason")
            ).lower()
            if needle not in haystack:
                continue

        filtered.append(row)
    return filtered


def load_summary_for_csv(csv_path: Path) -> str | None:
    """Load companion Gemini Markdown summary if present next to csv_path."""
    sum_path = summary_path_for_csv(csv_path)
    if not sum_path.exists() or not sum_path.is_file():
        return None
    return sum_path.read_text(encoding="utf-8")


def load_chronicle_for_csv(csv_path: Path) -> str | None:
    """Load companion HTML Chronicle edition if present, or build it from *_summary.md if available."""
    html_path = chronicle_path_for_csv(csv_path)
    if html_path.exists() and html_path.is_file():
        return html_path.read_text(encoding="utf-8")
    sum_path = summary_path_for_csv(csv_path)
    if sum_path.exists() and sum_path.is_file():
        rendered = render_chronicle_from_summary_file(sum_path, output_path=html_path)
        return rendered.read_text(encoding="utf-8")
    return None


def build_ui_run_config(
    *,
    model: str = "qwen3.5:9b",
    max_searches: int = 2,
    embed_model: str = "nomic-embed-text",
    min_cluster_size: int = 3,
    extract_concurrency: int = 8,
    only_extracted: bool = True,
    summarize_enabled: bool = True,
    gemini_model: str = DEFAULT_GEMINI_MODEL,
    output_dir: Path = Path("output"),
) -> RunConfig:
    """Build a RunConfig from Streamlit sidebar controls."""
    return RunConfig(
        model=model,
        max_searches=max(1, int(max_searches)),
        extraction=ExtractionConfig(
            concurrency=max(1, int(extract_concurrency)),
            only_extracted=bool(only_extracted),
        ),
        clustering=ClusteringConfig(
            embedding_model=embed_model.strip() or "nomic-embed-text",
            min_cluster_size=max(2, int(min_cluster_size)),
        ),
        summarizer=SummarizerConfig(
            enabled=bool(summarize_enabled),
            model=gemini_model.strip() or DEFAULT_GEMINI_MODEL,
        ),
        output_dir=output_dir,
    )


class StreamLogCaptureHandler(logging.Handler):
    """Thread-safe log handler storing pipeline log lines for UI status rendering."""

    def __init__(self, max_lines: int = 400) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._lines: list[str] = []
        self._max_lines = max(10, max_lines)

    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)
        with self._lock:
            self._lines.append(msg)
            if len(self._lines) > self._max_lines:
                self._lines = self._lines[-self._max_lines :]

    def snapshot(self) -> list[str]:
        with self._lock:
            return list(self._lines)


def get_fixed_categories() -> tuple[str, ...]:
    """Expose fixed categories tuple for UI modules and tests."""
    return FIXED_CATEGORIES
