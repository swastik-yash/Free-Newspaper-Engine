"""CSV export and console-only progress logging."""

from __future__ import annotations

import csv
import logging
from pathlib import Path


CSV_COLUMNS: list[str] = [
    "country",
    "genre",
    "time_period",
    "search_tag",
    "search_step",
    "filter_reason",
    "title",
    "source",
    "source_url",
    "published_at",
    "link",
    "resolved_url",
    "extraction_status",
    "extraction_error",
    "extracted_author",
    "extracted_date",
    "word_count",
    "article_text",
    "cluster_id",
    "cluster_status",
    "cluster_probability",
    "cluster_size",
    "cluster_keywords",
    "fetched_at",
]


def configure_console_logger(
    run_id: str,
    extra_handler: logging.Handler | None = None,
) -> logging.Logger:
    """Create a console-only logger for one pipeline run (writes no files to disk)."""
    logger = logging.getLogger(f"free_news.{run_id}")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    if not logger.handlers:
        formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)

    if extra_handler is not None and extra_handler not in logger.handlers:
        if extra_handler.formatter is None:
            extra_handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
        logger.addHandler(extra_handler)

    return logger


def close_run_logger(logger: logging.Logger) -> None:
    """Flush and close all handlers attached to a run logger."""
    for handler in list(logger.handlers):
        handler.flush()
        handler.close()
        logger.removeHandler(handler)


def write_articles_csv(
    articles: list[dict],
    output_path: Path,
    columns: list[str] | None = None,
) -> Path:
    """Write approved articles with extracted text and cluster labels to a UTF-8 BOM CSV file."""
    active_columns = columns or CSV_COLUMNS
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=active_columns, extrasaction="ignore")
        writer.writeheader()
        for row in articles:
            writer.writerow(row)
    return output_path
