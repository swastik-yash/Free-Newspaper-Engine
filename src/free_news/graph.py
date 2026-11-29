"""LangGraph workflow supporting general nation feeds and 5 fixed search categories."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Literal

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_ollama import ChatOllama
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from free_news.config import (
    CountrySpec,
    RunConfig,
    TimeWindow,
    parse_time_period,
    resolve_category,
    resolve_country,
)
from free_news.dedup import filter_new_articles
from free_news.filter import ArticleRelevanceFilter, is_transport_error
from free_news.rss import GoogleNewsRSSClient
from free_news.state import NewsAgentState


class SearchRSSNewsArgs(BaseModel):
    """Input arguments expected from the local LLM when calling search_rss_news."""

    country: str = Field(description="Target country code, e.g. US or IN")
    query: str = Field(
        description=(
            "Specific, non-empty 1-3 word search keyword derived from the category. "
            "Must never repeat a query already present in tried_queries."
        )
    )
    time_period: str = Field(description="Time window string, e.g. '1 day ago'")


@tool("search_rss_news", args_schema=SearchRSSNewsArgs)
def search_rss_news(country: str, query: str, time_period: str) -> str:
    """Search Google News RSS for a country, category keyword query, and time period."""
    return f"search_rss_news({country}, {query}, {time_period})"


def build_system_prompt(country: CountrySpec, category: str, time_period: str) -> str:
    """Create instructions keeping autonomous search queries strictly within the fixed category."""
    return (
        "You are an autonomous news-gathering agent using the `search_rss_news` tool.\n"
        f"User constraints (fixed): country={country.code} ({country.display_name}), "
        f"category={category}, time_period='{time_period}'.\n\n"
        "Instructions:\n"
        "1. Output ONLY a `search_rss_news` tool call on every turn. NEVER write summaries or stop early "
        "while searches remain — the system terminates the run automatically.\n"
        "2. Keep every `query` concise (1 to 3 words) so RSS returns substantial article volume; "
        "do NOT write 4-6 word sentences or repeat the country name inside `query`.\n"
        f"3. Stay strictly within '{category}'. Start with the core category term (e.g., '{category}'), "
        f"then explore distinct sub-topics within '{category}'.\n"
        "4. On every turn, inspect `tried_queries`, `new_approved_articles`, and `sample_rejected`, "
        "and pick a fresh keyword never used in `tried_queries` (avoid singular/plural variants like 'IPO' after 'IPOs').\n"
        f"5. Always pass country='{country.code}' and time_period='{time_period}'."
    )


def _create_default_llm(
    config: RunConfig,
    temperature: float | None = None,
    num_ctx: int | None = None,
) -> ChatOllama:
    return ChatOllama(
        model=config.model,
        base_url=config.ollama_base_url,
        temperature=config.temperature if temperature is None else temperature,
        num_ctx=config.num_ctx if num_ctx is None else num_ctx,
        reasoning=config.reasoning,
    )


_SINGULAR_EXCEPTIONS = frozenset(
    {
        "news",
        "series",
        "species",
        "macos",
        "ios",
        "chaos",
        "status",
        "campus",
        "focus",
        "virus",
        "minus",
        "plus",
        "basis",
        "crisis",
        "analysis",
        "thesis",
    }
)


def _singularize_token(token: str) -> str:
    if len(token) <= 3 or token in _SINGULAR_EXCEPTIONS or token.endswith(("ss", "us", "is")):
        return token
    if len(token) >= 5 and token.endswith("ies") and tok_prev(token) not in "aeiou":
        return f"{token[:-3]}y"
    if len(token) >= 5 and token.endswith(("ches", "shes", "xes", "zes", "sses")):
        return token[:-2]
    if len(token) >= 4 and token.endswith("s"):
        return token[:-1]
    return token


def tok_prev(token: str) -> str:
    return token[-4]


def _normalize_query_key(query: str) -> str:
    tokens = query.strip().lower().split()
    return " ".join(_singularize_token(tok) for tok in tokens)


def _extra_call_ids(tool_calls: list[dict]) -> list[str]:
    return [str(call.get("id") or f"skip_{idx}") for idx, call in enumerate(tool_calls[1:], start=1)]


def _extra_skipped_tool_messages(call_ids: list[str]) -> list[ToolMessage]:
    return [
        ToolMessage(
            content=json.dumps(
                {
                    "skipped": True,
                    "reason": "Only one search_rss_news call is executed per turn.",
                }
            ),
            tool_call_id=cid,
        )
        for cid in call_ids
    ]


def _build_step_entry(
    state: NewsAgentState,
    country_code: str,
    step: int,
    search_tag: str,
    rss_url: str,
    status: str,
    total_parsed: int,
    filtered_out_old: int,
    fetched_count: int,
    dedup_candidates: int,
    approved_articles: int,
    rejected_articles: int,
    duplicates_skipped: int,
    consecutive_empty: int,
    error: str | None = None,
) -> dict:
    return {
        "step": step,
        "country": country_code,
        "genre": state["genre"],
        "time_period": state["time_period"],
        "search_tag": search_tag,
        "rss_url": rss_url,
        "status": status,
        "total_parsed": total_parsed,
        "filtered_out_old": filtered_out_old,
        "fetched_count": fetched_count,
        "dedup_candidates": dedup_candidates,
        "approved_articles": approved_articles,
        "rejected_articles": rejected_articles,
        "new_articles": approved_articles,
        "duplicates_skipped": duplicates_skipped,
        "consecutive_empty": consecutive_empty,
        "total_searches": step,
        "error": error,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def _build_tool_payload(
    query_used: str,
    fetched_count: int,
    dedup_candidates: int,
    approved_articles: int,
    rejected_articles: int,
    duplicates_skipped: int,
    consecutive_empty: int,
    total_searches: int,
    state: NewsAgentState,
    tried_queries: list[str],
    sample_approved: list[str],
    sample_rejected: list[dict] | None = None,
    error: str | None = None,
) -> dict:
    searches_remaining = max(0, state["max_searches"] - total_searches)
    empty_left = max(0, state["max_consecutive_empty"] - consecutive_empty)
    next_action = (
        "Call search_rss_news now with a NEW 1-3 word keyword not in tried_queries. Do not summarize."
        if searches_remaining > 0 and empty_left > 0
        else "Stop limits reached."
    )
    payload: dict[str, Any] = {
        "query_used": query_used,
        "fetched_count": fetched_count,
        "dedup_candidates": dedup_candidates,
        "new_approved_articles": approved_articles,
        "rejected_articles": rejected_articles,
        "new_articles": approved_articles,
        "duplicates_skipped": duplicates_skipped,
        "consecutive_empty": consecutive_empty,
        "empty_runs_left_before_stop": empty_left,
        "searches_remaining": searches_remaining,
        "tried_queries": tried_queries,
        "sample_approved_headlines": sample_approved,
        "sample_rejected": sample_rejected or [],
        "next_action": next_action,
    }
    if error:
        payload["error"] = error
    return payload


def _handle_duplicate_query(
    state: NewsAgentState,
    config: RunConfig,
    country_code: str,
    raw_query: str,
    call_id: str,
    extra_msgs: list[ToolMessage],
    logger: logging.Logger,
) -> dict:
    tried_queries = list(state["tried_queries"])
    if state["repeat_nudges"] < config.max_repeat_nudges:
        next_nudges = state["repeat_nudges"] + 1
        logger.warning(
            "[%s] Duplicate/empty query '%s' nudged (%d/%d).",
            country_code,
            raw_query,
            next_nudges,
            config.max_repeat_nudges,
        )
        nudge_payload = {
            "error": "duplicate_or_empty_query",
            "message": (
                f"Query '{raw_query}' is empty or already tried. "
                "Choose a genuinely new keyword."
            ),
            "tried_queries": tried_queries,
            "searches_remaining": state["max_searches"] - state["total_searches"],
        }
        return {
            "repeat_nudges": next_nudges,
            "pending_candidates": [],
            "pending_search_context": None,
            "messages": [
                ToolMessage(content=json.dumps(nudge_payload), tool_call_id=call_id),
                *extra_msgs,
            ],
        }

    next_total = state["total_searches"] + 1
    next_empty = state["consecutive_empty"] + 1
    step_entry = _build_step_entry(
        state=state,
        country_code=country_code,
        step=next_total,
        search_tag=raw_query or "<empty>",
        rss_url="",
        status="duplicate_nudge_exhausted",
        total_parsed=0,
        filtered_out_old=0,
        fetched_count=0,
        dedup_candidates=0,
        approved_articles=0,
        rejected_articles=0,
        duplicates_skipped=0,
        consecutive_empty=next_empty,
        error="Exceeded repeat-query nudges.",
    )
    logger.warning(
        "[%s] Search %d/%d tag='%s' penalized after repeat nudges -> empty streak=%d/%d",
        country_code,
        next_total,
        state["max_searches"],
        raw_query,
        next_empty,
        state["max_consecutive_empty"],
    )
    payload = _build_tool_payload(
        query_used=raw_query,
        fetched_count=0,
        dedup_candidates=0,
        approved_articles=0,
        rejected_articles=0,
        duplicates_skipped=0,
        consecutive_empty=next_empty,
        total_searches=next_total,
        state=state,
        tried_queries=tried_queries,
        sample_approved=[],
        error="Exceeded repeat-query nudges.",
    )
    return {
        "total_searches": next_total,
        "consecutive_empty": next_empty,
        "repeat_nudges": 0,
        "pending_candidates": [],
        "pending_search_context": None,
        "step_logs": [*state["step_logs"], step_entry],
        "messages": [
            ToolMessage(content=json.dumps(payload), tool_call_id=call_id),
            *extra_msgs,
        ],
    }


def _resolve_stop_reason(state: NewsAgentState) -> str:
    if state.get("stop_reason"):
        return str(state["stop_reason"])
    if state["genre"].lower() == "general":
        return "general_feed_completed"
    if state["consecutive_empty"] >= state["max_consecutive_empty"]:
        return "consecutive_empty_limit"
    if state["total_searches"] >= state["max_searches"]:
        return "max_searches_reached"
    return "agent_stopped"


def build_news_graph(
    config: RunConfig,
    rss_client: GoogleNewsRSSClient | None = None,
    llm: Any | None = None,
    filter_llm: Any | None = None,
    logger: logging.Logger | None = None,
):
    """Build and compile the LangGraph StateGraph supporting general feeds and fixed categories."""
    active_logger = logger or logging.getLogger("free_news")
    active_rss = rss_client or GoogleNewsRSSClient(
        delay_sec=config.request_delay_sec,
        timeout_sec=config.request_timeout_sec,
    )
    active_filter_llm = (
        filter_llm
        if filter_llm is not None
        else _create_default_llm(
            config,
            temperature=config.filter_temperature,
            num_ctx=config.filter_num_ctx,
        )
    )
    bound_tool_llm: Any = None
    relevance_filter = ArticleRelevanceFilter(
        llm=active_filter_llm,
        batch_size=config.filter_batch_size,
        logger=active_logger,
        transport_retries=config.ollama_transport_retries,
        transport_retry_delay_sec=config.ollama_transport_retry_delay_sec,
    )

    def general_fetch_node(state: NewsAgentState) -> dict:
        country_spec = resolve_country(state["country"])
        time_window = parse_time_period(state["time_period"])
        active_logger.info("[%s] Fetching general nation RSS feeds (no search tag)...", country_spec.code)
        fetch_result = active_rss.fetch_general(country=country_spec, time_window=time_window)

        if fetch_result.error:
            step_entry = _build_step_entry(
                state=state,
                country_code=country_spec.code,
                step=1,
                search_tag="general",
                rss_url=fetch_result.url,
                status="fetch_error",
                total_parsed=0,
                filtered_out_old=0,
                fetched_count=0,
                dedup_candidates=0,
                approved_articles=0,
                rejected_articles=0,
                duplicates_skipped=0,
                consecutive_empty=1,
                error=fetch_result.error,
            )
            active_logger.error("[%s] General RSS fetch failed: %s", country_spec.code, fetch_result.error)
            return {
                "tried_queries": ["general"],
                "total_searches": 1,
                "consecutive_empty": 1,
                "pending_candidates": [],
                "pending_search_context": None,
                "step_logs": [*state["step_logs"], step_entry],
                "stop_reason": "general_fetch_error",
            }

        new_records, updated_titles, updated_links, duplicate_count = filter_new_articles(
            candidates=fetch_result.articles,
            seen_titles=state["seen_titles"],
            seen_links=state["seen_links"],
            country_code=country_spec.code,
            genre=state["genre"],
            time_period=state["time_period"],
            search_tag="general",
            search_step=1,
            similarity_threshold=config.similarity_threshold,
        )

        if not new_records:
            step_entry = _build_step_entry(
                state=state,
                country_code=country_spec.code,
                step=1,
                search_tag="general",
                rss_url=fetch_result.url,
                status="ok",
                total_parsed=fetch_result.total_parsed,
                filtered_out_old=fetch_result.filtered_out_old,
                fetched_count=len(fetch_result.articles),
                dedup_candidates=0,
                approved_articles=0,
                rejected_articles=0,
                duplicates_skipped=duplicate_count,
                consecutive_empty=1,
            )
            return {
                "tried_queries": ["general"],
                "seen_titles": updated_titles,
                "seen_links": updated_links,
                "total_searches": 1,
                "consecutive_empty": 1,
                "pending_candidates": [],
                "pending_search_context": None,
                "step_logs": [*state["step_logs"], step_entry],
            }

        total_batches = (len(new_records) + config.filter_batch_size - 1) // config.filter_batch_size
        active_logger.info(
            "[%s] General feeds | RSS fetched=%d dedup_new=%d dup=%d; filtering in %d batch(es)...",
            country_spec.code,
            len(fetch_result.articles),
            len(new_records),
            duplicate_count,
            total_batches,
        )
        return {
            "tried_queries": ["general"],
            "seen_titles": updated_titles,
            "seen_links": updated_links,
            "total_searches": 1,
            "pending_candidates": new_records,
            "pending_search_context": {
                "call_id": "general_0",
                "extra_call_ids": [],
                "query_used": "general",
                "rss_url": fetch_result.url,
                "total_parsed": fetch_result.total_parsed,
                "filtered_out_old": fetch_result.filtered_out_old,
                "fetched_count": len(fetch_result.articles),
                "duplicate_count": duplicate_count,
            },
        }

    def agent_node(state: NewsAgentState) -> dict:
        nonlocal bound_tool_llm
        if bound_tool_llm is None:
            active_base = llm if llm is not None else _create_default_llm(config)
            bound_tool_llm = active_base.bind_tools([search_rss_news])
        country_spec = resolve_country(state["country"])
        sys_msg = SystemMessage(
            content=build_system_prompt(
                country=country_spec,
                category=state["genre"],
                time_period=state["time_period"],
            )
        )
        messages = [sys_msg, *state["messages"]]
        max_attempts = config.ollama_transport_retries + 1
        for attempt in range(max_attempts):
            if attempt > 0 and config.ollama_transport_retry_delay_sec > 0:
                time.sleep(min(8.0, config.ollama_transport_retry_delay_sec * attempt))
            try:
                response = bound_tool_llm.invoke(messages)
                return {"messages": [response]}
            except Exception as exc:  # noqa: BLE001
                if not is_transport_error(exc) or attempt >= config.ollama_transport_retries:
                    raise
                active_logger.warning(
                    "[%s] Agent Ollama transport error (try %d/%d): %s",
                    country_spec.code,
                    attempt + 1,
                    max_attempts,
                    exc,
                )
        raise RuntimeError("Agent invocation failed")

    def search_node(state: NewsAgentState) -> dict:
        last_message = state["messages"][-1]
        tool_calls = getattr(last_message, "tool_calls", []) or []
        primary_call = tool_calls[0]
        call_id = str(primary_call.get("id") or "call_0")
        args = primary_call.get("args") or {}
        raw_query = str(args.get("query", "")).strip()
        query_key = _normalize_query_key(raw_query)

        country_spec = resolve_country(state["country"])
        time_window: TimeWindow = parse_time_period(state["time_period"])
        tried_queries = list(state["tried_queries"])
        tried_keys = {_normalize_query_key(q) for q in tried_queries}
        skipped_ids = _extra_call_ids(tool_calls)
        extra_msgs = _extra_skipped_tool_messages(skipped_ids)

        if not query_key or query_key in tried_keys:
            return _handle_duplicate_query(
                state=state,
                config=config,
                country_code=country_spec.code,
                raw_query=raw_query,
                call_id=call_id,
                extra_msgs=extra_msgs,
                logger=active_logger,
            )

        tried_queries.append(raw_query)
        next_total = state["total_searches"] + 1
        active_logger.info(
            "[%s] Search %d/%d | fetching RSS for tag='%s'...",
            country_spec.code,
            next_total,
            state["max_searches"],
            raw_query,
        )
        fetch_result = active_rss.fetch(
            query=raw_query,
            country=country_spec,
            time_window=time_window,
        )

        if fetch_result.error:
            next_empty = state["consecutive_empty"] + 1
            step_entry = _build_step_entry(
                state=state,
                country_code=country_spec.code,
                step=next_total,
                search_tag=raw_query,
                rss_url=fetch_result.url,
                status="fetch_error",
                total_parsed=0,
                filtered_out_old=0,
                fetched_count=0,
                dedup_candidates=0,
                approved_articles=0,
                rejected_articles=0,
                duplicates_skipped=0,
                consecutive_empty=next_empty,
                error=fetch_result.error,
            )
            active_logger.error(
                "[%s] Search %d/%d tag='%s' failed: %s (empty streak=%d/%d)",
                country_spec.code,
                next_total,
                state["max_searches"],
                raw_query,
                fetch_result.error,
                next_empty,
                state["max_consecutive_empty"],
            )
            payload = _build_tool_payload(
                query_used=raw_query,
                fetched_count=0,
                dedup_candidates=0,
                approved_articles=0,
                rejected_articles=0,
                duplicates_skipped=0,
                consecutive_empty=next_empty,
                total_searches=next_total,
                state=state,
                tried_queries=tried_queries,
                sample_approved=[],
                error=fetch_result.error,
            )
            return {
                "tried_queries": tried_queries,
                "total_searches": next_total,
                "consecutive_empty": next_empty,
                "repeat_nudges": 0,
                "stop_nudges": 0,
                "pending_candidates": [],
                "pending_search_context": None,
                "step_logs": [*state["step_logs"], step_entry],
                "messages": [
                    ToolMessage(content=json.dumps(payload), tool_call_id=call_id),
                    *extra_msgs,
                ],
            }

        new_records, updated_titles, updated_links, duplicate_count = filter_new_articles(
            candidates=fetch_result.articles,
            seen_titles=state["seen_titles"],
            seen_links=state["seen_links"],
            country_code=country_spec.code,
            genre=state["genre"],
            time_period=state["time_period"],
            search_tag=raw_query,
            search_step=next_total,
            similarity_threshold=config.similarity_threshold,
        )

        if not new_records:
            next_empty = state["consecutive_empty"] + 1
            step_entry = _build_step_entry(
                state=state,
                country_code=country_spec.code,
                step=next_total,
                search_tag=raw_query,
                rss_url=fetch_result.url,
                status="ok",
                total_parsed=fetch_result.total_parsed,
                filtered_out_old=fetch_result.filtered_out_old,
                fetched_count=len(fetch_result.articles),
                dedup_candidates=0,
                approved_articles=0,
                rejected_articles=0,
                duplicates_skipped=duplicate_count,
                consecutive_empty=next_empty,
            )
            active_logger.info(
                "[%s] Search %d/%d | tag='%s' | fetched=%d dedup_new=0 dup=%d old_filtered=%d | "
                "approved=0 rejected=0 | empty_streak=%d/%d",
                country_spec.code,
                next_total,
                state["max_searches"],
                raw_query,
                len(fetch_result.articles),
                duplicate_count,
                fetch_result.filtered_out_old,
                next_empty,
                state["max_consecutive_empty"],
            )
            payload = _build_tool_payload(
                query_used=raw_query,
                fetched_count=len(fetch_result.articles),
                dedup_candidates=0,
                approved_articles=0,
                rejected_articles=0,
                duplicates_skipped=duplicate_count,
                consecutive_empty=next_empty,
                total_searches=next_total,
                state=state,
                tried_queries=tried_queries,
                sample_approved=[],
            )
            return {
                "tried_queries": tried_queries,
                "seen_titles": updated_titles,
                "seen_links": updated_links,
                "total_searches": next_total,
                "consecutive_empty": next_empty,
                "repeat_nudges": 0,
                "stop_nudges": 0,
                "pending_candidates": [],
                "pending_search_context": None,
                "step_logs": [*state["step_logs"], step_entry],
                "messages": [
                    ToolMessage(content=json.dumps(payload), tool_call_id=call_id),
                    *extra_msgs,
                ],
            }

        total_batches = (len(new_records) + config.filter_batch_size - 1) // config.filter_batch_size
        active_logger.info(
            "[%s] Search %d/%d | tag='%s' | RSS fetched=%d dedup_new=%d dup=%d; filtering in %d batch(es)...",
            country_spec.code,
            next_total,
            state["max_searches"],
            raw_query,
            len(fetch_result.articles),
            len(new_records),
            duplicate_count,
            total_batches,
        )
        return {
            "tried_queries": tried_queries,
            "seen_titles": updated_titles,
            "seen_links": updated_links,
            "total_searches": next_total,
            "repeat_nudges": 0,
            "stop_nudges": 0,
            "pending_candidates": new_records,
            "pending_search_context": {
                "call_id": call_id,
                "extra_call_ids": skipped_ids,
                "query_used": raw_query,
                "rss_url": fetch_result.url,
                "total_parsed": fetch_result.total_parsed,
                "filtered_out_old": fetch_result.filtered_out_old,
                "fetched_count": len(fetch_result.articles),
                "duplicate_count": duplicate_count,
            },
        }

    def filter_node(state: NewsAgentState) -> dict:
        country_spec = resolve_country(state["country"])
        candidates = state["pending_candidates"]
        ctx = state["pending_search_context"] or {}

        approved_now, rejected_now = relevance_filter.classify_articles(
            candidates=candidates,
            country=country_spec,
            category=state["genre"],
        )

        approved_count = len(approved_now)
        rejected_count = len(rejected_now)
        next_empty = 0 if approved_count > 0 else state["consecutive_empty"] + 1
        current_step = state["total_searches"]
        query_used = str(ctx.get("query_used", ""))

        step_entry = _build_step_entry(
            state=state,
            country_code=country_spec.code,
            step=current_step,
            search_tag=query_used,
            rss_url=str(ctx.get("rss_url", "")),
            status="ok",
            total_parsed=int(ctx.get("total_parsed", 0)),
            filtered_out_old=int(ctx.get("filtered_out_old", 0)),
            fetched_count=int(ctx.get("fetched_count", len(candidates))),
            dedup_candidates=len(candidates),
            approved_articles=approved_count,
            rejected_articles=rejected_count,
            duplicates_skipped=int(ctx.get("duplicate_count", 0)),
            consecutive_empty=next_empty,
        )
        active_logger.info(
            "[%s] Search %d/%d | tag='%s' | fetched=%d dedup_new=%d dup=%d old_filtered=%d | "
            "ai_approved=%d ai_rejected=%d | empty_streak=%d/%d",
            country_spec.code,
            current_step,
            state["max_searches"],
            query_used,
            step_entry["fetched_count"],
            len(candidates),
            step_entry["duplicates_skipped"],
            step_entry["filtered_out_old"],
            approved_count,
            rejected_count,
            next_empty,
            state["max_consecutive_empty"],
        )

        sample_rejected = [
            {
                "title": rec["title"],
                "belongs_to_nation": rec["belongs_to_nation"],
                "reason": rec["filter_reason"],
            }
            for rec in rejected_now[:3]
        ]
        payload = _build_tool_payload(
            query_used=query_used,
            fetched_count=step_entry["fetched_count"],
            dedup_candidates=len(candidates),
            approved_articles=approved_count,
            rejected_articles=rejected_count,
            duplicates_skipped=step_entry["duplicates_skipped"],
            consecutive_empty=next_empty,
            total_searches=current_step,
            state=state,
            tried_queries=state["tried_queries"],
            sample_approved=[rec["title"] for rec in approved_now[:3]],
            sample_rejected=sample_rejected,
        )
        call_id = str(ctx.get("call_id", "call_0"))
        extra_msgs = _extra_skipped_tool_messages(list(ctx.get("extra_call_ids", [])))
        update: dict[str, Any] = {
            "approved_articles": [*state["approved_articles"], *approved_now],
            "pending_candidates": [],
            "pending_search_context": None,
            "consecutive_empty": next_empty,
            "stop_nudges": 0,
            "step_logs": [*state["step_logs"], step_entry],
        }
        if state["genre"].lower() != "general":
            update["messages"] = [
                ToolMessage(content=json.dumps(payload), tool_call_id=call_id),
                *extra_msgs,
            ]
        return update

    def nudge_stop_node(state: NewsAgentState) -> dict:
        next_nudges = state["stop_nudges"] + 1
        remaining = max(0, state["max_searches"] - state["total_searches"])
        active_logger.warning(
            "[%s] Agent omitted tool call with budget left (searches=%d/%d, empty=%d/%d); nudging (%d/%d).",
            state["country_code"],
            state["total_searches"],
            state["max_searches"],
            state["consecutive_empty"],
            state["max_consecutive_empty"],
            next_nudges,
            config.max_stop_nudges,
        )
        return {
            "stop_nudges": next_nudges,
            "messages": [
                HumanMessage(
                    content=(
                        f"Do NOT summarize or finish yet. You have {remaining} searches remaining "
                        f"and consecutive_empty={state['consecutive_empty']}/{state['max_consecutive_empty']}. "
                        "Call `search_rss_news` right now with a NEW 1-3 word keyword not in "
                        f"{state['tried_queries']}."
                    )
                )
            ],
        }

    def finalize_node(state: NewsAgentState) -> dict:
        reason = _resolve_stop_reason(state)
        active_logger.info(
            "[%s] Finished | stop_reason=%s | searches=%d | approved=%d | tags=%s",
            state["country_code"],
            reason,
            state["total_searches"],
            len(state["approved_articles"]),
            state["tried_queries"],
        )
        return {"stop_reason": reason}

    def route_start(state: NewsAgentState) -> Literal["general_fetch", "agent"]:
        return "general_fetch" if state["genre"].lower() == "general" else "agent"

    def route_after_agent(state: NewsAgentState) -> Literal["search", "nudge_stop", "finalize"]:
        last_message = state["messages"][-1]
        if isinstance(last_message, AIMessage) and getattr(last_message, "tool_calls", None):
            return "search"
        has_budget = (
            state["total_searches"] < state["max_searches"]
            and state["consecutive_empty"] < state["max_consecutive_empty"]
        )
        if has_budget and state["stop_nudges"] < config.max_stop_nudges:
            return "nudge_stop"
        return "finalize"

    def _next_step_after_counts(state: NewsAgentState) -> Literal["agent", "finalize"]:
        if state["genre"].lower() == "general":
            return "finalize"
        if state["consecutive_empty"] >= state["max_consecutive_empty"]:
            return "finalize"
        if state["total_searches"] >= state["max_searches"]:
            return "finalize"
        return "agent"

    def route_after_fetch(state: NewsAgentState) -> Literal["filter", "agent", "finalize"]:
        if state["pending_candidates"]:
            return "filter"
        return _next_step_after_counts(state)

    workflow = StateGraph(NewsAgentState)
    workflow.add_node("general_fetch", general_fetch_node)
    workflow.add_node("agent", agent_node)
    workflow.add_node("search", search_node)
    workflow.add_node("filter", filter_node)
    workflow.add_node("nudge_stop", nudge_stop_node)
    workflow.add_node("finalize", finalize_node)

    workflow.add_conditional_edges(
        START,
        route_start,
        {"general_fetch": "general_fetch", "agent": "agent"},
    )
    workflow.add_conditional_edges(
        "general_fetch",
        route_after_fetch,
        {"filter": "filter", "agent": "agent", "finalize": "finalize"},
    )
    workflow.add_conditional_edges(
        "agent",
        route_after_agent,
        {"search": "search", "nudge_stop": "nudge_stop", "finalize": "finalize"},
    )
    workflow.add_edge("nudge_stop", "agent")
    workflow.add_conditional_edges(
        "search",
        route_after_fetch,
        {"filter": "filter", "agent": "agent", "finalize": "finalize"},
    )
    workflow.add_conditional_edges(
        "filter",
        _next_step_after_counts,
        {"agent": "agent", "finalize": "finalize"},
    )
    workflow.add_edge("finalize", END)

    return workflow.compile()


def create_initial_state(
    country: CountrySpec,
    category: str,
    time_period: str,
    config: RunConfig,
) -> NewsAgentState:
    """Create initial LangGraph state for a single country pass."""
    canonical_category = resolve_category(category)
    return {
        "messages": [
            HumanMessage(
                content=(
                    f"Fetch recent news for:\n"
                    f"- Country: {country.display_name} ({country.code})\n"
                    f"- Category: {canonical_category}\n"
                    f"- Time period: {time_period}\n\n"
                    "Start by calling `search_rss_news` with your first keyword."
                )
            )
        ],
        "country": country.key,
        "country_code": country.code,
        "genre": canonical_category,
        "time_period": time_period,
        "tried_queries": [],
        "seen_titles": [],
        "seen_links": [],
        "approved_articles": [],
        "pending_candidates": [],
        "pending_search_context": None,
        "step_logs": [],
        "total_searches": 0,
        "consecutive_empty": 0,
        "repeat_nudges": 0,
        "stop_nudges": 0,
        "max_consecutive_empty": config.max_consecutive_empty,
        "max_searches": config.max_searches,
        "stop_reason": None,
    }
