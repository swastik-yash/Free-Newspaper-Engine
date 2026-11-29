"""CLI entrypoint and fast v2 single-pass end-to-end news pipeline."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from free_news.clusterer import cluster_articles
from free_news.config import (
    COUNTRY_SPECS,
    FIXED_CATEGORIES,
    ClusteringConfig,
    ExtractionConfig,
    RunConfig,
    SummarizerConfig,
    parse_time_period,
    resolve_category,
    resolve_countries,
)
from free_news.extractor import (
    ArticleContentExtractor,
    GoogleNewsURLDecoder,
    extract_articles_batch,
)
from free_news.graph import build_news_graph, create_initial_state
from free_news.newspaper import (
    chronicle_path_for_summary,
    edition_from_summarization_result,
    render_chronicle_from_summary_file,
    render_chronicle_html,
    write_chronicle_html,
)
from free_news.rss import GoogleNewsRSSClient
from free_news.storage import (
    close_run_logger,
    configure_console_logger,
    write_articles_csv,
)
from free_news.summarizer import (
    GeminiNewsSummarizer,
    SummarizationResult,
    summary_path_for_csv,
    write_summary_markdown,
)


def run_news_workflow(
    country: str,
    category: str,
    time_period: str,
    config: RunConfig,
    llm: Any | None = None,
    filter_llm: Any | None = None,
    rss_client: GoogleNewsRSSClient | None = None,
    decoder: GoogleNewsURLDecoder | None = None,
    extractor: ArticleContentExtractor | None = None,
    embedder: Any | None = None,
    summarizer: GeminiNewsSummarizer | None = None,
    extra_log_handler: Any | None = None,
) -> dict:
    """Execute search/general RSS -> AI filter -> decode+extract -> embeddings+HDBSCAN -> CSV -> Gemini summary."""
    load_dotenv(override=False)
    countries = resolve_countries(country)
    canonical_category = resolve_category(category)
    parse_time_period(time_period)

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    safe_category = "_".join(canonical_category.lower().split())
    country_slug = "_".join(spec.key for spec in countries)
    run_id = f"run_{safe_category}_{country_slug}_{timestamp}"

    logger = configure_console_logger(run_id, extra_handler=extra_log_handler)
    all_approved: list[dict] = []
    country_summaries: list[dict] = []

    try:
        logger.info(
            "Starting pipeline | model=%s | countries=%s | category=%s | time_period='%s' | "
            "max_searches=%d | max_empty=%d | filter_batch=%d | decode_batch=%d | extract_workers=%d",
            config.model,
            [spec.code for spec in countries],
            canonical_category,
            time_period,
            config.max_searches,
            config.max_consecutive_empty,
            config.filter_batch_size,
            config.extraction.decode_batch_size,
            config.extraction.concurrency,
        )

        recursion_limit = max(60, config.max_searches * 5 + 15)
        for spec in countries:
            app = build_news_graph(
                config=config,
                rss_client=rss_client,
                llm=llm,
                filter_llm=filter_llm,
                logger=logger,
            )
            initial_state = create_initial_state(
                country=spec,
                category=canonical_category,
                time_period=time_period,
                config=config,
            )
            final_state = app.invoke(
                initial_state,
                config={"recursion_limit": recursion_limit},
            )
            approved = final_state["approved_articles"]
            all_approved.extend(approved)
            country_summaries.append(
                {
                    "country": spec.code,
                    "display_name": spec.display_name,
                    "tags_used": final_state["tried_queries"],
                    "total_searches": final_state["total_searches"],
                    "consecutive_empty_at_exit": final_state["consecutive_empty"],
                    "stop_reason": final_state["stop_reason"],
                    "approved_articles": len(approved),
                }
            )

        extracted_rows, extraction_summary = extract_articles_batch(
            articles=all_approved,
            config=config.extraction,
            decoder=decoder,
            extractor=extractor,
            logger=logger,
        )

        clustered_rows, cluster_summary = cluster_articles(
            articles=extracted_rows,
            config=config.clustering,
            ollama_base_url=config.ollama_base_url,
            embedder=embedder,
            logger=logger,
        )

        csv_path = write_articles_csv(
            articles=clustered_rows,
            output_path=config.output_dir / f"news_{safe_category}_{country_slug}_{timestamp}.csv",
        )
        logger.info("Saved CSV: %s (%d rows)", csv_path, len(clustered_rows))

        summary_path: Path | None = None
        chronicle_path: Path | None = None
        summary_result: SummarizationResult | None = None
        if config.summarizer.enabled:
            active_summarizer = summarizer or GeminiNewsSummarizer(
                config=config.summarizer,
                logger=logger,
            )
            country_display = " & ".join(spec.display_name for spec in countries)
            summary_result = active_summarizer.summarize(
                clustered_rows,
                country_label=country_display,
                topic_label=canonical_category,
            )
            if summary_result.status == "summarized" and summary_result.markdown:
                summary_path = write_summary_markdown(
                    markdown=summary_result.markdown,
                    output_path=summary_path_for_csv(csv_path),
                )
                logger.info(
                    "Saved Gemini summary: %s (%d clusters, %d misc, %d refs, %d API calls)",
                    summary_path,
                    summary_result.cluster_count,
                    summary_result.misc_count,
                    len(summary_result.references),
                    summary_result.calls_made,
                )
                primary_edition = edition_from_summarization_result(
                    summary_result,
                    country=country_display,
                    category=canonical_category,
                )
                chronicle_html = render_chronicle_html(primary_edition)
                chronicle_path = write_chronicle_html(
                    chronicle_html,
                    chronicle_path_for_summary(summary_path),
                )
                logger.info("Saved Chronicle HTML: %s", chronicle_path)
    finally:
        close_run_logger(logger)

    return {
        "run_id": run_id,
        "category": canonical_category,
        "csv_path": csv_path,
        "summary_path": summary_path,
        "chronicle_path": chronicle_path,
        "summary_status": summary_result.status if summary_result else "disabled",
        "summary_error": summary_result.error if summary_result else None,
        "summary_markdown": summary_result.markdown if summary_result else "",
        "total_approved_articles": len(all_approved),
        "saved_rows": len(clustered_rows),
        "extraction_summary": extraction_summary,
        "cluster_summary": cluster_summary,
        "countries": country_summaries,
    }


def summarize_saved_csv(
    csv_path: Path,
    config: SummarizerConfig | None = None,
    summarizer: GeminiNewsSummarizer | None = None,
) -> tuple[Path | None, SummarizationResult]:
    """Read an existing pipeline CSV, summarize priority clusters via Gemini, and save *_summary.md."""
    load_dotenv(override=False)
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = [dict(row) for row in csv.DictReader(handle)]

    active_summarizer = summarizer or GeminiNewsSummarizer(config=config or SummarizerConfig())
    result = active_summarizer.summarize(rows)
    out_path: Path | None = None
    if result.status == "summarized" and result.markdown:
        out_path = write_summary_markdown(
            markdown=result.markdown,
            output_path=summary_path_for_csv(csv_path),
        )
        render_chronicle_from_summary_file(out_path)
    return out_path, result


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for the news pipeline."""
    parser = argparse.ArgumentParser(
        prog="free-news",
        description="Fast end-to-end news pipeline (no hardcoded heuristics, 7 fixed categories).",
    )
    parser.add_argument(
        "--country",
        default="India",
        help=(
            "Target country name/code or comma-separated list "
            "(e.g. 'India', 'USA', 'United Kingdom', 'India, USA'). Default: India."
        ),
    )
    parser.add_argument(
        "--list-countries",
        action="store_true",
        help="List all supported official Google News English countries and exit.",
    )
    parser.add_argument(
        "--category",
        "--genre",
        dest="category",
        default="Technology",
        help=(
            "Fixed genre: General, Technology, Business, Finance, Stock Market, Entertainment, Sports "
            "(aliases: tech, stocks). Default: Technology."
        ),
    )
    parser.add_argument(
        "--list-categories",
        action="store_true",
        help="List the 7 fixed supported genres and exit.",
    )
    parser.add_argument(
        "--time-period",
        default="1 day ago",
        help="Relative time window, e.g. '1 day ago', '2 days ago' (default: '1 day ago').",
    )
    parser.add_argument(
        "--max-searches",
        type=int,
        default=2,
        help="Maximum RSS search runs per country for non-general categories (default: 2).",
    )
    parser.add_argument(
        "--max-empty",
        type=int,
        default=2,
        help="Stop after this many consecutive zero-approved-article searches (default: 2).",
    )
    parser.add_argument(
        "--model",
        default="qwen3.5:9b",
        help="Local Ollama model name (default: qwen3.5:9b).",
    )
    parser.add_argument(
        "--ollama-url",
        default="http://localhost:11434",
        help="Ollama server base URL (default: http://localhost:11434).",
    )
    parser.add_argument(
        "--reasoning",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Enable Ollama thinking/reasoning tokens (default: --no-reasoning).",
    )
    parser.add_argument(
        "--num-ctx",
        type=int,
        default=4096,
        help="Ollama context window size in tokens (default: 4096).",
    )
    parser.add_argument(
        "--filter-batch-size",
        type=int,
        default=20,
        help="Number of headlines classified per AI filter batch call (default: 20).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Minimum delay in seconds between RSS HTTP calls (default: 1.0).",
    )
    parser.add_argument(
        "--extract-delay",
        type=float,
        default=0.25,
        help="Delay in seconds between Google News param GETs inside a decode batch (default: 0.25).",
    )
    parser.add_argument(
        "--extract-decode-batch-size",
        type=int,
        default=20,
        help="Google News links decoded per batchexecute POST chunk (default: 20).",
    )
    parser.add_argument(
        "--extract-decode-timeout",
        type=float,
        default=6.0,
        help="Timeout in seconds for Google News URL decoding requests (default: 6.0).",
    )
    parser.add_argument(
        "--extract-decode-concurrency",
        type=int,
        default=2,
        help="Parallel param-fetch workers inside each decode batch (default: 2).",
    )
    parser.add_argument(
        "--extract-host-delay",
        type=float,
        default=0.5,
        help="Minimum cooldown in seconds between requests to the same publisher host (default: 0.5).",
    )
    parser.add_argument(
        "--extract-timeout",
        type=float,
        default=12.0,
        help="Timeout in seconds for fetching each publisher page (default: 12.0).",
    )
    parser.add_argument(
        "--extract-concurrency",
        type=int,
        default=8,
        help="Concurrent workers for fetching publisher HTML pages (default: 8).",
    )
    parser.add_argument(
        "--extract-limit",
        type=int,
        default=None,
        help="Optional cap on number of Approved articles to crawl for text (default: all).",
    )
    parser.add_argument(
        "--only-extracted",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Keep only rows where full article text was successfully extracted (default: --only-extracted).",
    )
    parser.add_argument(
        "--summarize",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Generate priority cluster-wise summary via Gemini after clustering (default: --summarize).",
    )
    parser.add_argument(
        "--gemini-model",
        default="gemini-3.5-flash-lite",
        help="Gemini model used to summarize clusters (default: gemini-3.5-flash-lite).",
    )
    parser.add_argument(
        "--summarize-csv",
        type=Path,
        default=None,
        help="Summarize an existing output CSV with Gemini and write *_summary.md + *_chronicle.html without re-scraping.",
    )
    parser.add_argument(
        "--render-html",
        default=None,
        help="Render an existing *_summary.md file (or 'all' for all summaries in --output-dir) into *_chronicle.html.",
    )
    parser.add_argument(
        "--embed-model",
        default="nomic-embed-text",
        help="Ollama embedding model for article vectors (default: nomic-embed-text).",
    )
    parser.add_argument(
        "--embed-batch-size",
        type=int,
        default=32,
        help="Number of articles embedded per Ollama batch call (default: 32).",
    )
    parser.add_argument(
        "--min-cluster-size",
        type=int,
        default=3,
        help="Minimum HDBSCAN cluster size (default: 3).",
    )
    parser.add_argument(
        "--min-samples",
        type=int,
        default=None,
        help="Optional HDBSCAN min_samples (default: same as min_cluster_size).",
    )
    parser.add_argument(
        "--cluster-method",
        default="eom",
        choices=["eom", "leaf"],
        help="HDBSCAN cluster selection method (default: eom).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="Directory where the CSV output is saved (default: output).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    load_dotenv(override=False)
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.list_countries:
        print("Supported Countries (24):")
        for spec in COUNTRY_SPECS.values():
            print(f"  - {spec.code}: {spec.display_name} (key={spec.key}, hl={spec.hl}, ceid={spec.ceid})")
        return 0
    if args.list_categories:
        print(f"Fixed Categories ({len(FIXED_CATEGORIES)}):")
        for cat in FIXED_CATEGORIES:
            print(f"  - {cat}")
        return 0
    if args.summarize_csv is not None:
        try:
            sum_path, sum_res = summarize_saved_csv(
                args.summarize_csv,
                config=SummarizerConfig(model=args.gemini_model),
            )
        except FileNotFoundError as exc:
            parser.error(str(exc))
        if sum_res.status != "summarized" or sum_path is None:
            print(f"Summary ({sum_res.status}): {sum_res.error or 'No extracted articles to summarize.'}")
            return 1 if sum_res.status == "summarize_error" else 0
        print(
            f"Summary saved: {sum_path} ({sum_res.cluster_count} clusters, "
            f"{sum_res.misc_count} misc, {len(sum_res.references)} refs, {sum_res.calls_made} API call(s))"
        )
        print(f"Chronicle:  {chronicle_path_for_summary(sum_path)}")
        return 0
    if args.render_html is not None:
        target_arg = str(args.render_html).strip()
        if target_arg.lower() == "all":
            md_files = sorted(p for p in args.output_dir.glob("*_summary.md") if p.is_file())
            if not md_files:
                print(f"No *_summary.md files found in {args.output_dir}")
                return 0
            for md_file in md_files:
                out_html = render_chronicle_from_summary_file(md_file)
                print(f"Chronicle saved: {out_html}")
            return 0
        summary_file = Path(target_arg)
        try:
            out_html = render_chronicle_from_summary_file(summary_file)
        except FileNotFoundError as exc:
            parser.error(str(exc))
        print(f"Chronicle saved: {out_html}")
        return 0

    try:
        resolve_countries(args.country)
        resolve_category(args.category)
        parse_time_period(args.time_period)
    except ValueError as exc:
        parser.error(str(exc))

    config = RunConfig(
        model=args.model,
        ollama_base_url=args.ollama_url,
        reasoning=args.reasoning,
        num_ctx=args.num_ctx,
        max_searches=args.max_searches,
        max_consecutive_empty=args.max_empty,
        filter_batch_size=args.filter_batch_size,
        extraction=ExtractionConfig(
            decode_delay_sec=args.extract_delay,
            decode_batch_size=args.extract_decode_batch_size,
            decode_timeout_sec=args.extract_decode_timeout,
            decode_concurrency=args.extract_decode_concurrency,
            fetch_timeout_sec=args.extract_timeout,
            per_host_delay_sec=args.extract_host_delay,
            concurrency=args.extract_concurrency,
            limit=args.extract_limit,
            only_extracted=args.only_extracted,
        ),
        clustering=ClusteringConfig(
            embedding_model=args.embed_model,
            embed_batch_size=args.embed_batch_size,
            min_cluster_size=args.min_cluster_size,
            min_samples=args.min_samples,
            cluster_selection_method=args.cluster_method,
        ),
        summarizer=SummarizerConfig(
            enabled=args.summarize,
            model=args.gemini_model,
        ),
        request_delay_sec=args.delay,
        output_dir=args.output_dir,
    )
    result = run_news_workflow(
        country=args.country,
        category=args.category,
        time_period=args.time_period,
        config=config,
    )
    print(f"CSV saved:  {result['csv_path']} ({result['saved_rows']} rows)")
    print(f"Extract:    {result['extraction_summary']}")
    print(f"Clusters:   {result['cluster_summary']}")
    if result.get("summary_path"):
        print(f"Summary:    {result['summary_path']}")
    elif result.get("summary_error"):
        print(f"Summary err:{result['summary_error']}")
    if result.get("chronicle_path"):
        print(f"Chronicle:  {result['chronicle_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
