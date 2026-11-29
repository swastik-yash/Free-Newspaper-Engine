"""LangGraph state schema for the autonomous RSS news search agent."""

from __future__ import annotations

from typing import Annotated, Any
from typing_extensions import TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class NewsAgentState(TypedDict):
    """State carried across agent -> search -> filter -> finalize cycles."""

    messages: Annotated[list[AnyMessage], add_messages]
    country: str
    country_code: str
    genre: str
    time_period: str
    tried_queries: list[str]
    seen_titles: list[str]
    seen_links: list[str]
    approved_articles: list[dict]
    pending_candidates: list[dict]
    pending_search_context: dict[str, Any] | None
    step_logs: list[dict]
    total_searches: int
    consecutive_empty: int
    repeat_nudges: int
    stop_nudges: int
    max_consecutive_empty: int
    max_searches: int
    stop_reason: str | None
