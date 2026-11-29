# Free News (`free-news`) — Zero-Cost (`$0`) AI News Pipeline & 1920s Broadsheet Generator

> **Total Running Cost: `$0` (Completely Free)**
>
> Free News runs with **zero paid news APIs, zero scraping SaaS subscriptions, and zero per-token cloud bills**:
> - **News Discovery:** Free public Google News RSS feeds (`news.google.com/rss`)
> - **Search Planning & Filtering:** Runs 100% locally on your machine via **Ollama** (`qwen3.5:9b`)
> - **Article Extraction:** Built-in concurrent HTTP/2 fetcher (`httpx`) + `trafilatura` (no paid proxy or extractor API)
> - **Topic Clustering:** Local **Ollama** embeddings (`nomic-embed-text`) + `UMAP` + `HDBSCAN` + `TF-IDF`
> - **Summarization:** Uses **Google Gemini's Free Tier** (`gemini-3.5-flash-lite`) packed into minimal batched requests (and can be disabled anytime with `--no-summarize` for a 100% offline local pipeline)

---

## What This Project Does

**Free News** takes a **country**, a **news category**, and a **time window** (e.g., India · Technology · Last 1 day), automatically gathers relevant articles, extracts their full text, groups related stories into semantic topics, writes a cited research summary, and publishes a **customer-facing 1920s vintage newspaper web page** (`THE <COUNTRY'S> <GENRE> CHRONICLE`) styled with a `Chomsky` blackletter masthead, genre-specific muted ink accents, aged paper grain, and interactive reading modals.

```text
[Country + Category + Time Window]
        │
        ├── Category == "General" ──▶ Direct Google News Top Stories & Nation RSS
        └── Topic Category         ──▶ Local Ollama (qwen3.5:9b) LangGraph Agent ──▶ Google News Search RSS
                                                │
                                                ▼
                              UTC Date Cutoff & Fuzzy Title/Link Deduplication
                                                │
                                                ▼
                              Local Ollama (qwen3.5:9b) Nation Relevance Filter
                                                │
                                                ▼
                     Async Google News URL Decode + Concurrent HTTP/2 Full-Text Extraction
                                                │
                                                ▼
                    Local Ollama (nomic-embed-text) + UMAP/PCA + HDBSCAN Topic Clustering
                                                │
                       ┌────────────────────────┴────────────────────────┐
                       ▼                                                 ▼
         24-Column Dataset (.csv)                        Gemini Free-Tier Summary (*_summary.md)
                                                                         │
                                                                         ▼
                                               Single-Topic 1920s HTML Broadsheet (*_chronicle.html)
```

---

## Step-by-Step: How the Pipeline Works

1. **Discovery (`src/free_news/rss.py`, `src/free_news/graph.py`):**
   - If you pick **`General`**, the pipeline skips AI keyword planning and pulls directly from Google News Top Stories (`/rss`) and Nation Headlines (`/rss/headlines/section/topic/NATION`).
   - If you pick a topic category (**`Technology`**, **`Business`**, **`Finance`**, **`Stock Market`**, **`Entertainment`**, **`Sports`**), a LangGraph agent powered by local `qwen3.5:9b` proposes concise 1–3 word search keywords (`max_searches=2` per country by default), avoids duplicate or singular/plural repeats, and respects rate limits.
2. **Exact Time Filtering & Deduplication (`src/free_news/rss.py`, `src/free_news/dedup.py`):**
   - Drops articles older than your `--time-period` using exact UTC timestamps (`published_parsed`).
   - Removes duplicate links and near-identical headlines (`SequenceMatcher` similarity `>= 0.88`).
3. **AI Geographic Filtering (`src/free_news/filter.py`):**
   - Local `qwen3.5:9b` checks headlines and publisher domains in batches of 20 (`belongs_to_nation`) so foreign domestic news is filtered out without brittle hardcoded domain lists. Failed batches automatically bisect into smaller sub-batches for reliability.
4. **Full-Text Extraction (`src/free_news/extractor.py`):**
   - Resolves Google News wrapper URLs in async batches (`GoogleDecoderAsync` with session reset and 5-URL sub-batch retries).
   - Fetches publisher pages concurrently (`8` workers, `http2=True`, `0.5s` per-host politeness cooldown) and strips navigation/ads via `trafilatura`.
   - By default (`--only-extracted`), only successfully extracted full-text articles move forward.
5. **Semantic Clustering (`src/free_news/clusterer.py`):**
   - Embeds each extracted article with local `nomic-embed-text`, L2-normalizes vectors, reduces dimensionality with `UMAP` (falling back to `PCA` on small datasets), groups related stories using `HDBSCAN`, and labels clusters with top `TF-IDF` terms.
6. **Dataset & Cited Summary (`src/free_news/storage.py`, `src/free_news/summarizer.py`):**
   - Saves a single UTF-8 BOM CSV (`output/news_<category>_<country>_<timestamp>.csv`) with 24 columns.
   - Packs priority-ordered clusters (largest story groups first, unclustered noise last under *Miscellaneous*) into minimal Gemini Free-Tier calls (`gemini-3.5-flash-lite`), producing `output/*_summary.md` with verified inline superscript citations and a `## References` list.
7. **Customer-Facing Broadsheet Edition (`src/free_news/newspaper.py`):**
   - Automatically converts `*_summary.md` into a standalone, self-contained HTML broadsheet (`output/*_chronicle.html`) with `Chomsky.otf` embedded inline (works on any computer, online or offline), today's date, `Price: Free`, zero internal model/pipeline labels, and a unique vintage ink accent per category.

---

## Supported Countries & Categories

- **7 Fixed Categories** (pass with `--category` or `--genre`):
  - `General` — Printer's Black (`#2b2b2b`) · Masthead: `THE <COUNTRY> CHRONICLE`
  - `Technology` (alias `tech`) — Verdigris Teal (`#1d6a6a`) · Masthead: `THE <COUNTRY'S> TECHNOLOGY CHRONICLE`
  - `Business` — Prussian Navy (`#243b6b`) · Masthead: `THE <COUNTRY'S> BUSINESS CHRONICLE`
  - `Finance` — Antique Ochre (`#a8741a`) · Masthead: `THE <COUNTRY'S> FINANCE CHRONICLE`
  - `Stock Market` (alias `stocks`) — Bottle Green (`#2f5d3a`) · Masthead: `THE <COUNTRY'S> STOCK MARKET CHRONICLE`
  - `Entertainment` — Aubergine Plum (`#6b3a6b`) · Masthead: `THE <COUNTRY'S> ENTERTAINMENT CHRONICLE`
  - `Sports` — Oxblood Red (`#9b2c2c`) · Masthead: `THE <COUNTRY'S> SPORTS CHRONICLE`
- **24 Supported English Editions** (default: `India`; pass comma-separated lists like `"India, USA"`):
  `Australia`, `Botswana`, `Canada`, `Ethiopia`, `Ghana`, `India`, `Indonesia`, `Ireland`, `Israel`, `Kenya`, `Latvia`, `Malaysia`, `Namibia`, `New Zealand`, `Nigeria`, `Pakistan`, `Philippines`, `Singapore`, `South Africa`, `Tanzania`, `Uganda`, `United Kingdom`, `USA`, `Zimbabwe`.

---

## Installation & Setup

### Prerequisites
- **Python 3.12+**
- **[`uv`](https://docs.astral.sh/uv/)** (fast Python package & environment manager)
- **[Ollama](https://ollama.com/)** running locally (`http://localhost:11434`)
- **Free Google Gemini API key** from [Google AI Studio](https://aistudio.google.com/) (optional if running with `--no-summarize`)

### Setup Steps
1. **Clone or download this repository** and enter the folder:
   ```bash
   cd "Free News"
   ```
2. **Install Python dependencies:**
   ```bash
   uv sync
   ```
3. **Pull the two free local Ollama models:**
   ```bash
   ollama pull qwen3.5:9b
   ollama pull nomic-embed-text
   ```
4. **Add your free Gemini API key:**
   ```bash
   cp .env.example .env
   ```
   Open `.env` and replace the placeholder with your key:
   ```env
   GEMINI_API_KEY=your_gemini_api_key_here
   ```

---

## How to Use It

### Option 1: Run the Full Pipeline via CLI (`free-news`)

```bash
# 1. Standard run (India, Technology, last 1 day)
uv run free-news --category technology --time-period "1 day ago"

# 2. Stock Market news for India & USA over the last 2 days
uv run free-news --country "India, USA" --category "Stock Market" --time-period "2 days ago"

# 3. General top stories (direct RSS feeds, no search keyword loop)
uv run free-news --country India --category general --time-period "1 day ago"

# 4. Run 100% locally without calling Gemini (outputs CSV only)
uv run free-news --category business --no-summarize

# 5. Inspect all supported countries and categories
uv run free-news --list-countries
uv run free-news --list-categories
```

### Option 2: Re-Summarize or Re-Render Existing Files (Fast)

```bash
# Summarize an already-scraped CSV (creates *_summary.md + *_chronicle.html)
uv run free-news --summarize-csv output/news_technology_india_20261129_123833.csv

# Convert an existing *_summary.md into a vintage HTML broadsheet (0 API calls)
uv run free-news --render-html output/news_technology_india_20261129_123833_summary.md

# Convert all *_summary.md files in output/ at once
uv run free-news --render-html all
```

### Option 3: Launch the Web Workbench (`free-news-ui`)

```bash
uv run free-news-ui
```

Open `http://127.0.0.1:8501` in your browser to:
- Pick countries, category, time window, and worker settings in the sidebar and run the pipeline with live log streaming.
- Download or preview the generated **Chronicle Edition (`.html`)** and **Summary (`.md`)** in the **Chronicle Edition** tab.
- Filter clustered articles and inspect extracted bodies in the **Cluster & Article Explorer** tab.

### Option 4: Open a Generated Broadsheet Directly

Every generated `output/*_chronicle.html` file is **100% self-contained** (CSS, JavaScript, and `Chomsky.otf` are embedded inside the single HTML file), so you can double-click it, email it, or host it anywhere:

```bash
xdg-open output/news_technology_india_20261129_123833_chronicle.html
```

---

## Standalone Website Component (`web/newspaper/`)

If you want to embed the **7-genre interactive broadsheet** directly into your own website (with `All · General · Tech · Sports · Business · Stock Market · Entertainment · Finance` section tabs, `#genre` URL hash routing, period showcase stories, and genre-specific side boxes):

1. Serve the folder locally to preview:
   ```bash
   python3 -m http.server 8000
   ```
   Visit `http://localhost:8000/web/newspaper/newspaper.html` (or append `#tech`, `#finance`, `#sports`, etc.).
2. Follow [`web/newspaper/README.md`](web/newspaper/README.md) to drop `<section class="newspaper">`, `newspaper.css`, `newspaper.js`, and `Chomsky.otf` into any existing HTML page without CSS or JS conflicts.

---

## Useful CLI Flags

| Flag | Default | Description |
|---|---|---|
| `--country` | `India` | Country name/code or comma-separated list (e.g., `"India, USA"`) |
| `--category`, `--genre` | `Technology` | One of the 7 fixed categories (aliases: `tech`, `stocks`) |
| `--time-period` | `1 day ago` | Relative time window (`12 hours ago`, `1 day ago`, `2 days ago`, `7 days ago`) |
| `--max-searches` | `2` | Max RSS search iterations per country for non-General categories |
| `--model` | `qwen3.5:9b` | Local Ollama model for search planning and nation filtering |
| `--embed-model` | `nomic-embed-text` | Local Ollama embedding model for topic clustering |
| `--gemini-model` | `gemini-3.5-flash-lite` | Free-tier Gemini model for cluster summarization |
| `--only-extracted` / `--no-only-extracted` | `--only-extracted` | Keep only articles with extracted full text |
| `--summarize` / `--no-summarize` | `--summarize` | Enable or skip Gemini summarization and Chronicle HTML output |
| `--summarize-csv <path>` | `None` | Summarize an existing CSV into `*_summary.md` + `*_chronicle.html` |
| `--render-html <path\|all>` | `None` | Render existing `*_summary.md` file(s) into `*_chronicle.html` |
| `--output-dir` | `output` | Output directory for CSV, Markdown, and HTML files |

---

## Output Files Created Per Run

For a run such as `--country India --category technology`, files are written to `output/`:

- `news_technology_india_<timestamp>.csv` — 24-column structured dataset (metadata, extraction status, full article text, cluster ID, keywords).
- `news_technology_india_<timestamp>_summary.md` — Priority-ordered Markdown research briefing with inline superscript citations and References.
- `news_technology_india_<timestamp>_chronicle.html` — Single-topic, customer-facing 1920s broadsheet web page ready to open or publish.

---

## Project Layout

```text
├── .env.example                 # Template for GEMINI_API_KEY
├── .gitignore                   # Excludes .env, .venv/, tests/, agy.md, output/, logs/
├── pyproject.toml               # Package metadata & CLI entrypoints (free-news, free-news-ui)
├── uv.lock                      # Locked dependency versions
├── src/free_news/
│   ├── cli.py                   # End-to-end orchestrator & CLI entrypoint
│   ├── config.py                # 24 CountrySpecs, 7 categories, Pydantic configs
│   ├── rss.py                   # Google News RSS client & UTC cutoff parser
│   ├── dedup.py                 # Title normalization & fuzzy deduplication
│   ├── filter.py                # Batched AI nation-relevance classifier
│   ├── state.py & graph.py      # LangGraph search & filter workflow
│   ├── extractor.py             # Async Google News URL decoder & Trafilatura extractor
│   ├── clusterer.py             # Ollama embeddings + UMAP/PCA + HDBSCAN + TF-IDF
│   ├── storage.py               # 24-column CSV writer & console logger
│   ├── summarizer.py            # Gemini priority-cluster briefing generator
│   ├── newspaper.py             # Markdown-to-Broadsheet standalone HTML generator
│   ├── ui.py, ui_app.py, ui_helpers.py  # Streamlit workbench UI
│   └── templates/newspaper/     # Canonical CSS, JS, and Chomsky.otf assets
└── web/newspaper/               # Standalone multi-genre embeddable website bundle
```

---

## Uploading to GitHub

`.gitignore` is pre-configured to keep secrets, local virtual environments, logs, generated `output/` files, `agy.md`, and `tests/` out of your GitHub repository:

```bash
git init
git add .
git status   # Confirm .env, .venv/, tests/, agy.md, logs/, and output/ are excluded
git commit -m "Initial commit: Free News zero-cost pipeline and Chronicle template"
git branch -M main
git remote add origin <your-github-repo-url>
git push -u origin main
```

---

## Troubleshooting

- **Ollama connection error:** Start the Ollama service (`ollama serve`) and verify both models exist (`ollama list` should include `qwen3.5:9b` and `nomic-embed-text`).
- **`GEMINI_API_KEY not found`:** Copy `.env.example` to `.env` and add your key, or pass `--no-summarize` to run purely locally without Gemini.
- **Google Fonts offline fallback:** Standalone `*_chronicle.html` editions embed `Chomsky.otf` directly inside the HTML, so the blackletter masthead renders even offline; headlines and body fall back cleanly to `Georgia` / `Times New Roman` / `serif` when offline.
