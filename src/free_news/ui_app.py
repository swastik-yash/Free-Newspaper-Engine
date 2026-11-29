"""Streamlit UI application for launching and exploring free-news runs."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from free_news.cli import run_news_workflow, summarize_saved_csv
from free_news.config import SummarizerConfig
from free_news.newspaper import chronicle_path_for_csv
from free_news.summarizer import summary_path_for_csv
from free_news.ui_helpers import (
    DEFAULT_EMBED_MODELS,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_TIME_WINDOWS,
    StreamLogCaptureHandler,
    build_ui_run_config,
    filter_rows,
    get_country_choices,
    get_fixed_categories,
    list_saved_csvs,
    load_chronicle_for_csv,
    load_csv_rows,
    load_summary_for_csv,
    summarize_clusters,
)


def _get_output_dir() -> Path:
    return Path(os.environ.get("FREE_NEWS_OUTPUT_DIR", "output"))


def _execute_pipeline_with_progress(
    *,
    country: str,
    category: str,
    time_period: str,
    config: Any,
) -> dict:
    log_handler = StreamLogCaptureHandler()
    holder: dict[str, Any] = {"result": None, "error": None}

    def _worker() -> None:
        try:
            holder["result"] = run_news_workflow(
                country=country,
                category=category,
                time_period=time_period,
                config=config,
                extra_log_handler=log_handler,
            )
        except Exception as exc:  # noqa: BLE001
            holder["error"] = exc

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()

    with st.status(f"Running {category} pipeline for {country}...", expanded=True) as status_box:
        log_placeholder = st.empty()
        while thread.is_alive():
            lines = log_handler.snapshot()
            if lines:
                log_placeholder.code("\n".join(lines[-20:]), language="text")
            time.sleep(0.4)
        thread.join()

        lines = log_handler.snapshot()
        if lines:
            log_placeholder.code("\n".join(lines[-30:]), language="text")

        if holder["error"] is not None:
            status_box.update(label=f"Run failed: {holder['error']}", state="error")
            raise holder["error"]

        result = holder["result"]
        status_box.update(
            label=f"Completed: saved {result['saved_rows']} articles to {Path(result['csv_path']).name}",
            state="complete",
        )

    st.session_state["last_run_logs"] = log_handler.snapshot()
    st.session_state["last_run_summary"] = {
        "csv_path": str(result["csv_path"]),
        "saved_rows": result["saved_rows"],
        "extraction_summary": result["extraction_summary"],
        "cluster_summary": result["cluster_summary"],
    }
    st.session_state["selected_csv"] = str(result["csv_path"])
    return result


def render_app() -> None:
    """Render the Streamlit workbench for free-news."""
    st.set_page_config(page_title="Free News — Research Workbench", layout="wide")
    st.title("Free News — Research Workbench")
    st.caption(
        "AI-filtered Google News RSS discovery, fast HTTP/2 article extraction, "
        "and HDBSCAN topic clustering."
    )

    output_dir = _get_output_dir()
    categories = get_fixed_categories()
    countries = get_country_choices()

    with st.sidebar:
        st.header("Run Pipeline")
        selected_countries = st.multiselect(
            "Countries / Regions",
            options=countries,
            default=["India"] if "India" in countries else [countries[0]],
        )
        if not selected_countries:
            st.warning("Select at least one country.")
        selected_category = st.selectbox("Genre", options=list(categories), index=1)
        if selected_category.lower() == "general":
            st.caption("General fetches Top Stories + Nation feeds directly without search keywords.")

        selected_window = st.selectbox("Time Window", options=list(DEFAULT_TIME_WINDOWS), index=1)
        max_searches = st.number_input(
            "Max searches per country",
            min_value=1,
            max_value=20,
            value=2,
            step=1,
            disabled=(selected_category.lower() == "general"),
        )
        embed_choice = st.selectbox("Embedding model", options=list(DEFAULT_EMBED_MODELS), index=0)
        only_extracted_run = st.checkbox("Save only extracted articles", value=True)
        summarize_run = st.checkbox("Summarize with Gemini", value=True)

        with st.expander("Advanced settings"):
            llm_model = st.text_input("Ollama LLM model", value="qwen3.5:9b")
            gemini_model = st.text_input("Gemini summary model", value=DEFAULT_GEMINI_MODEL)
            extract_concurrency = st.slider("Extract workers", min_value=1, max_value=16, value=8)
            min_cluster_size = st.slider("Min HDBSCAN cluster size", min_value=2, max_value=10, value=3)

        run_clicked = st.button(
            "Run pipeline",
            type="primary",
            use_container_width=True,
            disabled=not selected_countries,
        )

    target_country = ", ".join(selected_countries)

    if run_clicked:
        cfg = build_ui_run_config(
            model=llm_model.strip() or "qwen3.5:9b",
            max_searches=int(max_searches),
            embed_model=embed_choice,
            min_cluster_size=int(min_cluster_size),
            extract_concurrency=int(extract_concurrency),
            only_extracted=bool(only_extracted_run),
            summarize_enabled=bool(summarize_run),
            gemini_model=gemini_model.strip() or DEFAULT_GEMINI_MODEL,
            output_dir=output_dir,
        )
        try:
            _execute_pipeline_with_progress(
                country=target_country,
                category=selected_category,
                time_period=selected_window,
                config=cfg,
            )
        except Exception as exc:  # noqa: BLE001
            st.error(f"Pipeline execution error: {exc}")

    if st.session_state.get("last_run_logs"):
        with st.expander("Latest run logs", expanded=False):
            st.code("\n".join(st.session_state["last_run_logs"]), language="text")

    csv_files = list_saved_csvs(output_dir)
    if not csv_files:
        st.info(
            "No saved CSV runs found in output/. Configure options in the sidebar and click "
            "'Run pipeline' to create your first dataset."
        )
        return

    csv_paths_str = [str(path) for path in csv_files]
    preferred = st.session_state.get("selected_csv")
    default_idx = csv_paths_str.index(preferred) if preferred in csv_paths_str else 0

    col_sel, col_dl = st.columns([4, 1])
    with col_sel:
        selected_csv_str = st.selectbox(
            "Saved dataset",
            options=csv_paths_str,
            index=default_idx,
            format_func=lambda p: Path(p).name,
        )
        st.session_state["selected_csv"] = selected_csv_str

    active_csv = Path(selected_csv_str)
    rows = load_csv_rows(active_csv)

    with col_dl:
        st.write("")
        st.write("")
        st.download_button(
            "Download CSV",
            data=active_csv.read_bytes(),
            file_name=active_csv.name,
            mime="text/csv",
            use_container_width=True,
        )

    extracted_count = sum(1 for row in rows if row.get("extraction_status") == "extracted")
    cluster_options = summarize_clusters(rows)
    cluster_count = sum(1 for opt in cluster_options if "cluster_id" in opt)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Articles", len(rows))
    m2.metric("Extracted Text", extracted_count)
    m3.metric("Topic Clusters", cluster_count)
    first_genre = rows[0].get("genre", "-") if rows else "-"
    first_window = rows[0].get("time_period", "-") if rows else "-"
    m4.metric("Category / Window", f"{first_genre} ({first_window})")

    tab_summary, tab_articles = st.tabs(["Chronicle Edition", "Cluster & Article Explorer"])

    with tab_summary:
        active_gemini = gemini_model.strip() or DEFAULT_GEMINI_MODEL
        existing_md = load_summary_for_csv(active_csv)
        existing_html = load_chronicle_for_csv(active_csv)
        chronicle_file = chronicle_path_for_csv(active_csv)

        s_col1, s_col2, s_col3 = st.columns([2, 1, 1])
        with s_col1:
            trigger_summary = st.button(
                "Re-generate Summary & Chronicle" if existing_md else "Generate Summary & Chronicle",
                type="primary" if not existing_md else "secondary",
            )
        if trigger_summary:
            with st.spinner("Generating briefing and customer-facing Chronicle edition..."):
                sum_path, sum_res = summarize_saved_csv(
                    active_csv,
                    config=SummarizerConfig(model=active_gemini),
                )
            if sum_res.status == "summarized" and sum_path is not None:
                existing_md = sum_res.markdown
                existing_html = load_chronicle_for_csv(active_csv)
                st.success(f"Saved Chronicle edition: {chronicle_file.name}")
            else:
                st.error(f"Generation {sum_res.status}: {sum_res.error or 'No extracted articles found.'}")

        if existing_html:
            with s_col2:
                st.download_button(
                    "Download Broadsheet (.html)",
                    data=existing_html.encode("utf-8"),
                    file_name=chronicle_file.name,
                    mime="text/html",
                    use_container_width=True,
                )
            with s_col3:
                sum_file = summary_path_for_csv(active_csv)
                if existing_md and sum_file.exists():
                    st.download_button(
                        "Download Summary (.md)",
                        data=existing_md.encode("utf-8"),
                        file_name=sum_file.name,
                        mime="text/markdown",
                        use_container_width=True,
                    )
            st.info(
                f"Customer-facing vintage broadsheet ready at `{chronicle_file}`."
            )
            if st.checkbox("Preview Broadsheet in Workbench", value=False):
                components.html(existing_html, height=920, scrolling=True)
        else:
            st.info(
                "No Chronicle broadsheet generated for this dataset yet. Click the button above "
                "to create the summary Markdown and standalone HTML broadsheet edition."
            )

    with tab_articles:
        f1, f2, f3 = st.columns([2, 2, 1])
        with f1:
            chosen_cluster = st.selectbox(
                "Topic cluster filter",
                options=cluster_options,
                format_func=lambda item: item["label"],
            )
        with f2:
            search_text = st.text_input("Filter articles", value="", placeholder="Search title, source, keywords...")
        with f3:
            st.write("")
            st.write("")
            view_only_extracted = st.checkbox("Extracted only", value=False)

        visible_rows = filter_rows(
            rows,
            cluster_key=chosen_cluster["key"],
            query_text=search_text,
            only_extracted=view_only_extracted,
        )

        if not visible_rows:
            st.warning("No articles match the active cluster/text filters.")
            return

        col_list, col_reader = st.columns([1.05, 1.35], gap="large")
        with col_list:
            st.subheader(f"Articles ({len(visible_rows)})")
            labels = [
                f"{i + 1}. {row.get('title', 'Untitled')[:95]} — {row.get('source', 'Unknown')}"
                for i, row in enumerate(visible_rows)
            ]
            selected_idx = st.radio(
                "Select an article to inspect",
                options=list(range(len(visible_rows))),
                format_func=lambda i: labels[i],
                label_visibility="collapsed",
            )

        article = visible_rows[selected_idx]
        with col_reader:
            st.subheader(article.get("title") or "Untitled Article")
            meta_parts = [
                f"Source: **{article.get('source') or 'Unknown'}**",
                f"Published: `{article.get('published_at') or '-'}`",
                f"Country: `{article.get('country') or '-'}`",
            ]
            st.markdown(" | ".join(meta_parts))

            cid = article.get("cluster_id", "-1")
            ckw = article.get("cluster_keywords") or "Noise / Unclustered"
            st.caption(
                f"Cluster: `{cid}` ({ckw}) · Search tag: `{article.get('search_tag') or '-'}` · "
                f"AI filter: `{article.get('filter_reason') or '-'}`"
            )

            target_url = article.get("resolved_url") or article.get("link") or ""
            if target_url:
                st.markdown(f"[Open original article]({target_url})")

            st.divider()
            body = (article.get("article_text") or "").strip()
            if body:
                st.write(body)
            else:
                status = article.get("extraction_status") or "not extracted"
                err = article.get("extraction_error") or "No extracted body available."
                st.info(f"Extraction status: `{status}` — {err}")


if __name__ == "__main__":
    render_app()
