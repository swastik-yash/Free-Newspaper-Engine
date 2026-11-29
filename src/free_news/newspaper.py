"""Markdown-to-Broadsheet parser and self-contained HTML Chronicle renderer."""

from __future__ import annotations

import base64
import html
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from free_news.config import CATEGORY_ALIASES, COUNTRY_SPECS, resolve_category
from free_news.summarizer import SummarizationResult


_TEMPLATE_DIR = Path(__file__).resolve().parent / "templates" / "newspaper"

_GENRE_KEY_MAP: dict[str, str] = {
    "general": "general",
    "technology": "tech",
    "tech": "tech",
    "sports": "sports",
    "business": "business",
    "stock market": "stock-market",
    "stock_market": "stock-market",
    "stock-market": "stock-market",
    "stocks": "stock-market",
    "entertainment": "entertainment",
    "finance": "finance",
}

_GENRE_DISPLAY_MAP: dict[str, str] = {
    "general": "General",
    "tech": "Technology",
    "sports": "Sports",
    "business": "Business",
    "stock-market": "Stock Market",
    "entertainment": "Entertainment",
    "finance": "Finance",
}

_COUNTRY_DISPLAY_BY_SLUG: dict[str, str] = {
    spec.key: spec.display_name for spec in COUNTRY_SPECS.values()
}

_CATEGORY_SLUGS_DESC: list[tuple[str, str]] = sorted(
    [("_".join(alias.lower().split()), canonical) for alias, canonical in CATEGORY_ALIASES.items()],
    key=lambda kv: len(kv[0]),
    reverse=True,
)

_TITLE_RE = re.compile(
    r"^#\s+Latest\s+(.+?)\s+(General|Technology|Business|Finance|Stock Market|Entertainment|Sports)\s+News\s*$",
    re.IGNORECASE,
)
_REF_LINE_RE = re.compile(
    r"^-\s*<sup>(\d+)</sup>\s*(.+?)(?:\s+(?:\u2014|--)\s+\*([^*]+)\*)?\s*$"
)
_MD_LINK_RE = re.compile(r"^\[(.+)\]\((https?://[^\s)]+)\)$")
_SUP_TAG_RE = re.compile(r"<sup>([\d,\s]+)</sup>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_COUNT_SUFFIX_RE = re.compile(r"\s*\(\d+\s+articles?\)\s*$", re.IGNORECASE)
_NUMBER_PREFIX_RE = re.compile(r"^\d+\.\s*")
_FILENAME_TS_RE = re.compile(r"^(?:news_)?(.+?)_(\d{8}_\d{6})(?:_summary)?$")

_NON_SPLIT_ABBREVS = (
    "mr.",
    "mrs.",
    "ms.",
    "dr.",
    "prof.",
    "st.",
    "rs.",
    "no.",
    "vs.",
    "ltd.",
    "inc.",
    "co.",
    "govt.",
    "jan.",
    "feb.",
    "mar.",
    "apr.",
    "aug.",
    "sept.",
    "oct.",
    "nov.",
    "dec.",
)


def chronicle_path_for_summary(summary_path: Path) -> Path:
    """Return the companion HTML Chronicle path for a *_summary.md file."""
    stem = summary_path.stem
    if stem.endswith("_summary"):
        base = stem[: -len("_summary")]
    else:
        base = stem
    return summary_path.with_name(f"{base}_chronicle.html")


def chronicle_path_for_csv(csv_path: Path) -> Path:
    """Return the companion HTML Chronicle path for an output CSV file."""
    return csv_path.with_name(f"{csv_path.stem}_chronicle.html")


def normalize_chronicle_genre(raw_genre: str | None) -> str:
    """Map category names/aliases to the broadsheet's canonical CSS data-genre slug."""
    cleaned = " ".join(str(raw_genre or "general").strip().lower().replace("_", " ").split())
    return _GENRE_KEY_MAP.get(cleaned, cleaned.replace(" ", "-"))


def format_possessive_country(country: str) -> str:
    """Return possessive country label for the masthead (e.g. India -> India's)."""
    cleaned = " ".join(str(country or "").strip().split())
    if not cleaned:
        return "National"
    return f"{cleaned}'" if cleaned.lower().endswith("s") else f"{cleaned}'s"


def _strip_citations_for_display(text: str) -> str:
    no_sup = _SUP_TAG_RE.sub("", text)
    no_tags = _HTML_TAG_RE.sub("", no_sup)
    return re.sub(r"\s+([.,;:!?])", r"\1", " ".join(no_tags.split())).strip()


def _extract_citation_numbers(text: str) -> list[int]:
    seen: list[int] = []
    for match in _SUP_TAG_RE.finditer(text):
        for tok in match.group(1).split(","):
            tok = tok.strip()
            if tok.isdigit():
                num = int(tok)
                if num > 0 and num not in seen:
                    seen.append(num)
    return seen


def _split_sentences_preserving_citations(paragraph: str) -> list[str]:
    """Split a multi-sentence summary paragraph at clean boundaries without breaking citations or decimals."""
    text = " ".join(paragraph.split())
    if not text:
        return []

    sentences: list[str] = []
    start = 0
    idx = 0
    n = len(text)

    while idx < n:
        ch = text[idx]
        if ch in ".!?":
            end = idx + 1
            # Consume closing quotes/parens or immediate <sup>...</sup> attached to the sentence ending
            while end < n and text[end] in "'\"\u201d\u2019)]":
                end += 1
            if text[end:].lower().startswith("<sup>"):
                close_sup = text.lower().find("</sup>", end)
                if close_sup != -1:
                    end = close_sup + len("</sup>")
            if end < n and text[end] == " ":
                prev_chunk = text[max(0, idx - 12) : idx + 1].lower()
                is_decimal = idx > 0 and idx + 1 < n and text[idx - 1].isdigit() and text[idx + 1].isdigit()
                is_abbrev = any(prev_chunk.endswith(abbr) for abbr in _NON_SPLIT_ABBREVS)
                is_initial = idx >= 2 and text[idx - 2] in " ." and text[idx - 1].isalpha()
                next_char = text[end + 1] if end + 1 < n else ""
                if not is_decimal and not is_abbrev and not is_initial and (next_char.isupper() or next_char in "\"'\u201c"):
                    sentences.append(text[start:end].strip())
                    start = end + 1
                    idx = start
                    continue
        idx += 1

    tail = text[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences


def _chunk_lead_paragraphs(paragraph: str) -> list[str]:
    """Break a dense 4-7 sentence summary paragraph into readable 2-sentence broadsheet paragraphs."""
    sentences = _split_sentences_preserving_citations(paragraph)
    if len(sentences) <= 2:
        return [paragraph.strip()] if paragraph.strip() else []
    chunks: list[str] = []
    for i in range(0, len(sentences), 2):
        chunks.append(" ".join(sentences[i : i + 2]).strip())
    return chunks


def _infer_meta_from_path(summary_path: Path | None) -> tuple[str | None, str | None]:
    if summary_path is None:
        return None, None
    stem_match = _FILENAME_TS_RE.match(summary_path.stem)
    if not stem_match:
        return None, None
    body_slug = stem_match.group(1)

    inferred_category: str | None = None
    country_part = body_slug
    for cat_slug, cat_label in _CATEGORY_SLUGS_DESC:
        prefix = f"{cat_slug}_"
        if body_slug.startswith(prefix):
            inferred_category = cat_label
            country_part = body_slug[len(prefix) :]
            break

    if not country_part:
        return None, inferred_category

    if country_part in _COUNTRY_DISPLAY_BY_SLUG:
        return _COUNTRY_DISPLAY_BY_SLUG[country_part], inferred_category

    # Handle multi-country slugs joined by '_'
    remaining = country_part
    found_countries: list[str] = []
    sorted_keys = sorted(_COUNTRY_DISPLAY_BY_SLUG.keys(), key=len, reverse=True)
    while remaining:
        matched_key = next(
            (k for k in sorted_keys if remaining == k or remaining.startswith(f"{k}_")),
            None,
        )
        if matched_key is None:
            found_countries = []
            break
        found_countries.append(_COUNTRY_DISPLAY_BY_SLUG[matched_key])
        remaining = remaining[len(matched_key) :].lstrip("_")

    country_label = " & ".join(found_countries) if found_countries else country_part.replace("_", " ").title()
    return country_label, inferred_category


def _clean_story_heading(raw_heading: str) -> tuple[str, bool]:
    cleaned = _NUMBER_PREFIX_RE.sub("", raw_heading.strip())
    cleaned = _COUNT_SUFFIX_RE.sub("", cleaned).strip()
    is_misc = cleaned.lower() == "miscellaneous"
    if is_misc:
        return "Miscellaneous Dispatches", True
    return cleaned, False


def _build_story_record(
    *,
    story_id: str,
    title: str,
    summary_paragraphs: list[str],
    key_points: list[str],
    genre_key: str,
    genre_label: str,
    country_label: str,
    edition_date_str: str,
    dateline_prefix: str,
    is_lead: bool,
) -> dict[str, Any]:
    raw_body_text = "\n\n".join(summary_paragraphs).strip()
    if is_lead and len(summary_paragraphs) == 1:
        paragraphs = _chunk_lead_paragraphs(summary_paragraphs[0])
    elif not is_lead and len(summary_paragraphs) == 1:
        paragraphs = _chunk_lead_paragraphs(summary_paragraphs[0])
    else:
        paragraphs = [p.strip() for p in summary_paragraphs if p.strip()]

    # Derive crisp italic deck and ruled pull quote strictly from real summary text
    deck = ""
    pull_quote = ""
    if key_points:
        deck = _strip_citations_for_display(key_points[0])
        if len(key_points) > 1:
            pull_quote = _strip_citations_for_display(key_points[1])
        elif len(paragraphs) > 1:
            pull_quote = _strip_citations_for_display(paragraphs[-1])
    elif paragraphs:
        sents = _split_sentences_preserving_citations(paragraphs[0])
        if sents:
            deck = _strip_citations_for_display(sents[0])
        if len(sents) > 1:
            pull_quote = _strip_citations_for_display(sents[1])

    all_citations: list[int] = []
    for chunk in [*paragraphs, *key_points]:
        for num in _extract_citation_numbers(chunk):
            if num not in all_citations:
                all_citations.append(num)

    return {
        "id": story_id,
        "title": title,
        "deck": deck,
        "genre": genre_key,
        "genreLabel": genre_label,
        "byline": "By Our Special Correspondents" if is_lead else "By The Chronicle Desk",
        "dateline": dateline_prefix,
        "date": edition_date_str,
        "body": paragraphs if paragraphs else [raw_body_text],
        "keyPoints": key_points,
        "pullQuote": pull_quote,
        "isLead": is_lead,
        "isSpecial": is_lead,
        "citations": all_citations,
    }


def _parse_reference_line(line: str) -> dict[str, Any] | None:
    match = _REF_LINE_RE.match(line.strip())
    if not match:
        return None
    num = int(match.group(1))
    link_part = match.group(2).strip()
    source = html.unescape((match.group(3) or "").strip())

    link_match = _MD_LINK_RE.match(link_part)
    if link_match:
        raw_title = link_match.group(1)
        url = link_match.group(2).strip()
    else:
        raw_title = link_part
        url = ""

    clean_title = html.unescape(raw_title).replace("\\[", "[").replace("\\]", "]").strip()
    return {
        "num": num,
        "title": clean_title,
        "source": source,
        "url": url,
    }


def parse_summary_markdown(
    md_text: str,
    *,
    country: str | None = None,
    category: str | None = None,
    summary_path: Path | None = None,
    edition_date: datetime | None = None,
) -> dict[str, Any]:
    """Parse a generated *_summary.md briefing into a clean customer-facing Chronicle edition dict."""
    path_country, path_category = _infer_meta_from_path(summary_path)
    resolved_country = (country or "").strip() or path_country or ""
    resolved_category = (category or "").strip() or path_category or ""

    lines = md_text.splitlines()
    for line in lines[:10]:
        title_match = _TITLE_RE.match(line.strip())
        if title_match:
            raw_possessive = title_match.group(1).strip()
            raw_cat = title_match.group(2).strip()
            if not resolved_country:
                resolved_country = re.sub(r"(?:'s|')$", "", raw_possessive).strip()
            if not resolved_category:
                resolved_category = raw_cat
            break

    if not resolved_country:
        resolved_country = "India"
    if not resolved_category:
        resolved_category = "General"

    try:
        canonical_category = resolve_category(resolved_category)
    except ValueError:
        canonical_category = resolved_category

    genre_key = normalize_chronicle_genre(canonical_category)
    genre_label = _GENRE_DISPLAY_MAP.get(genre_key, canonical_category)
    country_possessive = format_possessive_country(resolved_country)

    ref_date = edition_date or datetime.now()
    edition_date_str = ref_date.strftime("%B %d, %Y").replace(" 0", " ")
    dateline_prefix = f"{resolved_country.upper()}, {ref_date.strftime('%b %d').replace(' 0', ' ')} \u2014"

    preamble_parts: list[str] = []
    overview_parts: list[str] = []
    sections: list[dict[str, Any]] = []
    references: list[dict[str, Any]] = []

    current_section: dict[str, Any] | None = None
    mode = "preamble"

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped == "---":
            continue
        if stripped.startswith("# ") and not stripped.startswith("## "):
            continue
        # Strip internal model/clustering metadata line completely
        if stripped.lower().startswith("*generated by"):
            continue

        if stripped.startswith("## "):
            heading_text = stripped[3:].strip()
            lower_heading = heading_text.lower()
            if lower_heading == "executive overview":
                mode = "overview"
                current_section = None
            elif lower_heading == "references":
                mode = "references"
                current_section = None
            else:
                mode = "section"
                clean_title, is_misc = _clean_story_heading(heading_text)
                current_section = {
                    "title": clean_title,
                    "is_misc": is_misc,
                    "paragraphs": [],
                    "bullets": [],
                }
                sections.append(current_section)
            continue

        if mode == "preamble":
            preamble_parts.append(stripped)
        elif mode == "overview":
            overview_parts.append(stripped)
        elif mode == "references":
            ref_entry = _parse_reference_line(stripped)
            if ref_entry is not None:
                references.append(ref_entry)
        elif mode == "section" and current_section is not None:
            if stripped.startswith("- "):
                current_section["bullets"].append(stripped[2:].strip())
            else:
                current_section["paragraphs"].append(stripped)

    if not sections and preamble_parts:
        sections.append(
            {
                "title": f"{resolved_country} {genre_label} Briefing",
                "is_misc": False,
                "paragraphs": preamble_parts,
                "bullets": [],
            }
        )

    # Order non-misc clusters first, Miscellaneous last
    non_misc = [s for s in sections if not s["is_misc"]]
    misc_sections = [s for s in sections if s["is_misc"]]
    ordered_sections = [*non_misc, *misc_sections]

    stories: list[dict[str, Any]] = []
    for idx, sec in enumerate(ordered_sections):
        is_lead = idx == 0 and not sec["is_misc"]
        stories.append(
            _build_story_record(
                story_id=f"{genre_key}-{idx + 1}",
                title=sec["title"],
                summary_paragraphs=sec["paragraphs"],
                key_points=sec["bullets"],
                genre_key=genre_key,
                genre_label=genre_label,
                country_label=resolved_country,
                edition_date_str=edition_date_str,
                dateline_prefix=dateline_prefix,
                is_lead=is_lead,
            )
        )

    return {
        "genre": genre_key,
        "genreLabel": genre_label,
        "country": resolved_country,
        "countryPossessive": country_possessive,
        "overview": " ".join(overview_parts).strip(),
        "stories": stories,
        "references": references,
    }


def edition_from_summarization_result(
    result: SummarizationResult,
    *,
    country: str,
    category: str,
    edition_date: datetime | None = None,
) -> dict[str, Any]:
    """Convert an in-memory SummarizationResult into a clean Chronicle edition dict."""
    canonical_category = resolve_category(category)
    genre_key = normalize_chronicle_genre(canonical_category)
    genre_label = _GENRE_DISPLAY_MAP.get(genre_key, canonical_category)
    country_possessive = format_possessive_country(country)

    ref_date = edition_date or datetime.now()
    edition_date_str = ref_date.strftime("%B %d, %Y").replace(" 0", " ")
    dateline_prefix = f"{country.upper()}, {ref_date.strftime('%b %d').replace(' 0', ' ')} \u2014"

    stories: list[dict[str, Any]] = []
    for idx, cat in enumerate(result.categories):
        is_misc = cat.cluster_id < 0 or cat.category_title.strip().lower() == "miscellaneous"
        title = "Miscellaneous Dispatches" if is_misc else cat.category_title.strip()
        is_lead = idx == 0 and not is_misc
        stories.append(
            _build_story_record(
                story_id=f"{genre_key}-{idx + 1}",
                title=title,
                summary_paragraphs=[cat.summary] if cat.summary else [],
                key_points=list(cat.key_points),
                genre_key=genre_key,
                genre_label=genre_label,
                country_label=country,
                edition_date_str=edition_date_str,
                dateline_prefix=dateline_prefix,
                is_lead=is_lead,
            )
        )

    references = [
        {
            "num": ref.cite_num,
            "title": html.unescape(ref.title).replace("\\[", "[").replace("\\]", "]"),
            "source": html.unescape(ref.source),
            "url": ref.url,
        }
        for ref in result.references
    ]

    return {
        "genre": genre_key,
        "genreLabel": genre_label,
        "country": country,
        "countryPossessive": country_possessive,
        "overview": result.overview,
        "stories": stories,
        "references": references,
    }


def discover_sibling_editions(
    output_dir: Path,
    primary_edition: dict[str, Any],
    *,
    exclude_path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Gather the newest *_summary.md per genre in output_dir so genre tabs switch between real runs."""
    editions: dict[str, dict[str, Any]] = {
        primary_edition["genre"]: primary_edition,
    }
    if not output_dir.exists() or not output_dir.is_dir():
        return editions

    summary_files = sorted(
        (p for p in output_dir.glob("*_summary.md") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for md_file in summary_files:
        if exclude_path is not None and md_file.resolve() == exclude_path.resolve():
            continue
        parsed = parse_summary_markdown(
            md_file.read_text(encoding="utf-8"),
            summary_path=md_file,
        )
        g_key = parsed["genre"]
        if g_key not in editions and parsed["stories"]:
            editions[g_key] = parsed

    return editions


def _load_template_assets() -> tuple[str, str]:
    css = (_TEMPLATE_DIR / "newspaper.css").read_text(encoding="utf-8")
    font_path = _TEMPLATE_DIR / "Chomsky.otf"
    if font_path.exists():
        b64_font = base64.b64encode(font_path.read_bytes()).decode("ascii")
        css = css.replace(
            'url("Chomsky.otf")',
            f'url("data:font/opentype;base64,{b64_font}")',
        )
    js = (_TEMPLATE_DIR / "newspaper.js").read_text(encoding="utf-8")
    return css, js


def render_chronicle_html(
    primary_edition: dict[str, Any],
    *,
    sibling_editions: dict[str, dict[str, Any]] | None = None,
    edition_date: datetime | None = None,
) -> str:
    """Render a self-contained customer-facing 1920s HTML broadsheet from parsed summary data."""
    css_text, js_text = _load_template_assets()
    editions = dict(sibling_editions) if sibling_editions else {primary_edition["genre"]: primary_edition}
    if primary_edition["genre"] not in editions:
        editions[primary_edition["genre"]] = primary_edition

    ref_date = edition_date or datetime.now()
    long_date = ref_date.strftime("%A, %B %d, %Y").replace(" 0", " ")
    active_genre = primary_edition["genre"]
    country = primary_edition["country"]
    country_poss = primary_edition["countryPossessive"]
    genre_label = primary_edition["genreLabel"]
    if active_genre in {"all", "general"}:
        masthead_title = f"THE {country} CHRONICLE".upper()
    else:
        masthead_title = f"THE {country_poss} {genre_label} CHRONICLE".upper()

    payload = {
        "mode": "live",
        "country": country,
        "countryPossessive": country_poss,
        "defaultGenre": active_genre,
        "establishedLine": "Est. 1902",
        "priceLine": "Price: Free",
        "publisherName": "The Chronicle Press",
        "editions": editions,
    }

    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    safe_css = css_text.replace("</style", "<\\/style")
    safe_js = js_text.replace("</script", "<\\/script")

    noscript_stories = "".join(
        f"<article><h2>{html.escape(s['title'])}</h2>"
        f"<p>{html.escape(_strip_citations_for_display(' '.join(s['body'])))}</p></article>"
        for s in primary_edition.get("stories", [])[:6]
    )

    return (
        "<!DOCTYPE html>\n"
        "<html lang=\"en\">\n"
        "<head>\n"
        "  <meta charset=\"UTF-8\">\n"
        "  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\">\n"
        f"  <title>{html.escape(masthead_title)}</title>\n"
        "  <link rel=\"preconnect\" href=\"https://fonts.googleapis.com\">\n"
        "  <link rel=\"preconnect\" href=\"https://fonts.gstatic.com\" crossorigin>\n"
        "  <link rel=\"stylesheet\" href=\"https://fonts.googleapis.com/css2?family=Courier+Prime:ital,wght@0,400;0,700;1,400&family=EB+Garamond:ital,wght@0,400;0,500;0,600;0,700;1,400;1,600&family=Playfair+Display:ital,wght@0,600;0,700;0,800;0,900;1,400;1,700&family=UnifrakturMaguntia&display=swap\">\n"
        "  <style>\n"
        f"{safe_css}\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        f"  <section class=\"newspaper\" data-genre=\"{html.escape(active_genre)}\" aria-label=\"{html.escape(masthead_title)}\">\n"
        "    <noscript>\n"
        "      <header class=\"np-masthead\">\n"
        f"        <h1 class=\"np-masthead-title\">{html.escape(masthead_title)}</h1>\n"
        "        <div class=\"np-edition-strip\">\n"
        "          <span>Est. 1902</span>\n"
        f"          <span>{html.escape(long_date)}</span>\n"
        "          <span>Price: Free</span>\n"
        "        </div>\n"
        "      </header>\n"
        f"      <p>{html.escape(_strip_citations_for_display(primary_edition.get('overview', '')))}</p>\n"
        f"      {noscript_stories}\n"
        "    </noscript>\n"
        "    <script type=\"application/json\" class=\"newspaper-data\">\n"
        f"{safe_json}\n"
        "    </script>\n"
        "  </section>\n"
        "  <script>\n"
        f"{safe_js}\n"
        "  </script>\n"
        "</body>\n"
        "</html>\n"
    )


def write_chronicle_html(html_content: str, output_path: Path) -> Path:
    """Write rendered standalone HTML Chronicle broadsheet to disk."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_content, encoding="utf-8")
    return output_path


def render_chronicle_from_summary_file(
    summary_path: Path,
    *,
    country: str | None = None,
    category: str | None = None,
    include_sibling_editions: bool = False,
    output_path: Path | None = None,
) -> Path:
    """Read an existing *_summary.md file and write its companion *_chronicle.html edition."""
    if not summary_path.exists():
        raise FileNotFoundError(f"Summary Markdown file not found: {summary_path}")
    md_text = summary_path.read_text(encoding="utf-8")
    primary = parse_summary_markdown(
        md_text,
        country=country,
        category=category,
        summary_path=summary_path,
    )
    siblings = (
        discover_sibling_editions(summary_path.parent, primary, exclude_path=summary_path)
        if include_sibling_editions
        else None
    )
    html_text = render_chronicle_html(primary, sibling_editions=siblings)
    target = output_path or chronicle_path_for_summary(summary_path)
    return write_chronicle_html(html_text, target)
