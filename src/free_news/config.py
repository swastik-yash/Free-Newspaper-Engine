"""Configuration, country mappings, fixed categories, and time-period parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, Field


@dataclass(frozen=True)
class CountrySpec:
    """Google News RSS regional parameters for a supported English edition."""

    key: str
    code: str
    display_name: str
    gl: str
    hl: str
    ceid: str
    geo_term: str | None = None


_EXTRA_REGIONS: tuple[tuple[str, str, str], ...] = (
    ("IN", "India", "India"),
    ("AU", "Australia", "Australia"),
    ("BW", "Botswana", "Botswana"),
    ("CA", "Canada", "Canada"),
    ("ET", "Ethiopia", "Ethiopia"),
    ("GH", "Ghana", "Ghana"),
    ("ID", "Indonesia", "Indonesia"),
    ("IE", "Ireland", "Ireland"),
    ("IL", "Israel", "Israel"),
    ("KE", "Kenya", "Kenya"),
    ("LV", "Latvia", "Latvia"),
    ("MY", "Malaysia", "Malaysia"),
    ("NA", "Namibia", "Namibia"),
    ("NZ", "New Zealand", "New Zealand"),
    ("NG", "Nigeria", "Nigeria"),
    ("PK", "Pakistan", "Pakistan"),
    ("PH", "Philippines", "Philippines"),
    ("SG", "Singapore", "Singapore"),
    ("ZA", "South Africa", "South Africa"),
    ("TZ", "Tanzania", "Tanzania"),
    ("UG", "Uganda", "Uganda"),
    ("GB", "United Kingdom", "UK"),
    ("ZW", "Zimbabwe", "Zimbabwe"),
)


COUNTRY_SPECS: dict[str, CountrySpec] = {
    "usa": CountrySpec(
        key="usa",
        code="US",
        display_name="USA",
        gl="US",
        hl="en-US",
        ceid="US:en",
    ),
}

for _code, _name, _geo_term in _EXTRA_REGIONS:
    _key = _name.lower().replace(" ", "_")
    COUNTRY_SPECS[_key] = CountrySpec(
        key=_key,
        code=_code,
        display_name=_name,
        gl=_code,
        hl=f"en-{_code}",
        ceid=f"{_code}:en",
        geo_term=_geo_term,
    )

COUNTRY_ALIASES: dict[str, str] = {
    "usa": "usa",
    "us": "usa",
    "united states": "usa",
    "uk": "united_kingdom",
    "britain": "united_kingdom",
    "great britain": "united_kingdom",
}
for _spec_key, _spec in COUNTRY_SPECS.items():
    COUNTRY_ALIASES[_spec_key] = _spec_key
    COUNTRY_ALIASES[_spec.code.lower()] = _spec_key
    COUNTRY_ALIASES[_spec.display_name.lower()] = _spec_key
    COUNTRY_ALIASES[f"english ({_spec.display_name.lower()})"] = _spec_key


FIXED_CATEGORIES: tuple[str, ...] = (
    "General",
    "Technology",
    "Business",
    "Finance",
    "Stock Market",
    "Entertainment",
    "Sports",
)

CATEGORY_ALIASES: dict[str, str] = {
    "general": "General",
    "technology": "Technology",
    "tech": "Technology",
    "business": "Business",
    "finance": "Finance",
    "stock market": "Stock Market",
    "stocks": "Stock Market",
    "entertainment": "Entertainment",
    "sports": "Sports",
}


def resolve_category(category: str) -> str:
    """Resolve a user category/genre string to one of the 7 fixed Proper Noun categories."""
    cleaned = " ".join(category.strip().lower().split())
    canonical = CATEGORY_ALIASES.get(cleaned)
    if not canonical:
        allowed = ", ".join(FIXED_CATEGORIES)
        raise ValueError(f"Unsupported category '{category}'. Allowed categories: {allowed}.")
    return canonical


def resolve_country(country: str) -> CountrySpec:
    """Resolve a single country name or code to its CountrySpec."""
    normalized = " ".join(country.strip().lower().split())
    canonical = COUNTRY_ALIASES.get(normalized)
    if not canonical:
        supported = ", ".join(f"{spec.code} ({spec.display_name})" for spec in COUNTRY_SPECS.values())
        raise ValueError(f"Unsupported country '{country}'. Supported: {supported}.")
    return COUNTRY_SPECS[canonical]


def resolve_countries(country_arg: str) -> list[CountrySpec]:
    """Resolve single or comma-separated country names/codes into CountrySpec entries."""
    normalized = " ".join(country_arg.strip().lower().split())
    if not normalized:
        raise ValueError("Country argument cannot be empty.")

    resolved: list[CountrySpec] = []
    seen_codes: set[str] = set()
    for token in country_arg.split(","):
        if not token.strip():
            continue
        spec = resolve_country(token)
        if spec.code not in seen_codes:
            seen_codes.add(spec.code)
            resolved.append(spec)
    if not resolved:
        raise ValueError("No valid countries provided.")
    return resolved


@dataclass(frozen=True)
class TimeWindow:
    """Parsed relative time window for Google News RSS and UTC cutoff filtering."""

    raw: str
    when_token: str
    delta: timedelta

    def cutoff_utc(self, now: datetime | None = None) -> datetime:
        """Compute the earliest UTC timestamp accepted for this window."""
        reference = now or datetime.now(timezone.utc)
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=timezone.utc)
        return reference - self.delta


_TIME_PATTERN = re.compile(
    r"^(\d+)\s*(h|hr|hrs|hour|hours|d|day|days|w|wk|wks|week|weeks)(?:\s+ago)?$",
    re.IGNORECASE,
)


def parse_time_period(time_period: str) -> TimeWindow:
    """Parse expressions like '1 day ago', '2 days ago', '12 hours ago', or '1d'."""
    cleaned = " ".join(time_period.strip().split())
    match = _TIME_PATTERN.match(cleaned)
    if not match:
        raise ValueError(
            f"Unsupported time period '{time_period}'. "
            "Examples: '1 day ago', '2 days ago', '12 hours ago', '1d'."
        )

    value = int(match.group(1))
    unit = match.group(2).lower()
    if value <= 0:
        raise ValueError(f"Time period value must be positive, got '{time_period}'.")

    if unit.startswith("h"):
        return TimeWindow(raw=cleaned, when_token=f"{value}h", delta=timedelta(hours=value))
    if unit.startswith("w"):
        days = value * 7
        return TimeWindow(raw=cleaned, when_token=f"{days}d", delta=timedelta(days=days))
    return TimeWindow(raw=cleaned, when_token=f"{value}d", delta=timedelta(days=value))


class ExtractionConfig(BaseModel):
    """Runtime settings for async-batched Google News URL decoding and article text extraction."""

    decode_delay_sec: float = Field(default=0.25, ge=0.0)
    decode_batch_size: int = Field(default=20, ge=1, le=50)
    decode_timeout_sec: float = Field(default=6.0, gt=0.0)
    decode_concurrency: int = Field(default=2, ge=1, le=8)
    decode_max_retries: int = Field(default=1, ge=0)
    fetch_timeout_sec: float = Field(default=12.0, gt=0.0)
    fetch_max_retries: int = Field(default=1, ge=0)
    per_host_delay_sec: float = Field(default=0.5, ge=0.0)
    concurrency: int = Field(default=8, ge=1, le=16)
    limit: int | None = Field(default=None, ge=1)
    only_extracted: bool = Field(default=True)


class ClusteringConfig(BaseModel):
    """Runtime settings for Ollama embeddings (nomic-embed-text), UMAP reduction, and HDBSCAN clustering."""

    embedding_model: str = Field(default="nomic-embed-text")
    embed_batch_size: int = Field(default=32, ge=1, le=128)
    embed_max_chars: int = Field(default=10000, ge=256)
    embed_transport_retries: int = Field(default=2, ge=0)
    embed_transport_retry_delay_sec: float = Field(default=2.5, ge=0.0)
    umap_n_components: int = Field(default=5, ge=2, le=50)
    umap_n_neighbors: int = Field(default=15, ge=2, le=100)
    min_cluster_size: int = Field(default=3, ge=2)
    min_samples: int | None = Field(default=None, ge=1)
    cluster_selection_method: Literal["eom", "leaf"] = Field(default="eom")
    random_state: int = Field(default=42)


class SummarizerConfig(BaseModel):
    """Runtime settings for free-tier Gemini cluster summarization with citations."""

    enabled: bool = Field(default=True)
    model: str = Field(default="gemini-3.5-flash-lite")
    max_chars_per_article: int = Field(default=2200, ge=200, le=12000)
    max_chars_per_request: int = Field(default=90000, ge=10000)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_retries: int = Field(default=2, ge=0)
    retry_delay_sec: float = Field(default=8.0, ge=0.0)


class RunConfig(BaseModel):
    """Runtime defaults for the unified news pipeline."""

    model: str = Field(default="qwen3.5:9b")
    ollama_base_url: str = Field(default="http://localhost:11434")
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    num_ctx: int = Field(default=4096, ge=1024)
    reasoning: bool = Field(default=False)
    max_searches: int = Field(default=2, ge=1)
    max_consecutive_empty: int = Field(default=2, ge=1)
    max_repeat_nudges: int = Field(default=2, ge=0)
    max_stop_nudges: int = Field(default=2, ge=0)
    request_delay_sec: float = Field(default=1.0, ge=0.0)
    request_timeout_sec: float = Field(default=25.0, gt=0.0)
    similarity_threshold: float = Field(default=0.88, ge=0.0, le=1.0)
    filter_batch_size: int = Field(default=20, ge=1, le=50)
    filter_num_ctx: int = Field(default=4096, ge=1024)
    filter_temperature: float = Field(default=0.0, ge=0.0, le=1.0)
    ollama_transport_retries: int = Field(default=2, ge=0)
    ollama_transport_retry_delay_sec: float = Field(default=2.5, ge=0.0)
    extraction: ExtractionConfig = Field(default_factory=ExtractionConfig)
    clustering: ClusteringConfig = Field(default_factory=ClusteringConfig)
    summarizer: SummarizerConfig = Field(default_factory=SummarizerConfig)
    output_dir: Path = Field(default=Path("output"))
