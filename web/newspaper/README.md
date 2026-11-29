# The Chronicle — Vintage 1920s Broadsheet Component

A self-contained, text-only 1920s broadsheet component (`newspaper.html`, `newspaper.css`, `newspaper.js`).

- **Zero external images:** All visual texture comes from aged newsprint gradients, inline SVG paper grain, organic ink blotches, hairline rules, and monochrome SVG printer ornaments.
- **Zero global CSS leakage:** Every rule is scoped under `.newspaper` — safe to drop into any existing site or template without altering `body`, `html`, `h1`–`h6`, `a`, `p`, or `*`.
- **Zero global JS variables:** All script logic lives inside an IIFE exposing only `window.FreeNewsChronicle`.

---

## 1. How to Embed in Your Website

1. Copy `newspaper.css`, `newspaper.js`, and `Chomsky.otf` into your site's static assets folder.
2. Link the stylesheet and script where appropriate, and place `<section class="newspaper" data-genre="general">` wherever the news section should appear:

```html
<link rel="stylesheet" href="/assets/newspaper.css">

<section class="newspaper" data-genre="tech">
  <script type="application/json" class="newspaper-data">
    {
      "mode": "showcase",
      "country": "India",
      "defaultGenre": "tech",
      "stories": [
        {
          "title": "Your Headline Here",
          "deck": "Italic subheadline explaining the dispatch.",
          "genre": "tech",
          "byline": "By Our Special Correspondent",
          "dateline": "NEW DELHI, Nov 29 —",
          "date": "November 29, 1926",
          "pullQuote": "A memorable quote framed by thin rules.",
          "body": ["Paragraph one...", "Paragraph two..."]
        }
      ]
    }
  </script>
</section>

<script src="/assets/newspaper.js" defer></script>
```

You can also mount data programmatically after fetching from an API:

```js
fetch("/api/news.json")
  .then((res) => res.json())
  .then((payload) => {
    const host = document.querySelector("#my-news-section");
    window.FreeNewsChronicle.mount(host, {
      mode: "showcase",
      country: "India",
      defaultGenre: "all",
      stories: payload.stories
    });
  });
```

---

## 2. How to Change Fonts and Colors

All tokens live at the top of `.newspaper` inside `newspaper.css`:

```css
.newspaper {
  --np-paper-light: #f4ecd8;
  --np-paper-mid: #ede2c7;
  --np-paper-edge: #e8dcc0;
  --np-ink: #1a1a1a;
  --np-font-masthead: "Chomsky", "UnifrakturMaguntia", "Playfair Display", Georgia, serif;
  --np-font-display: "Playfair Display", Georgia, serif;
  --np-font-body: "EB Garamond", Georgia, serif;
  --np-fs-display: clamp(2.15rem, 3.3vw, 2.95rem);
  --np-fs-heading: clamp(1.24rem, 1.52vw, 1.48rem);
  --np-fs-body: clamp(1.03rem, 1.08vw, 1.125rem);
}
```

Update those custom properties (or override them on `.newspaper` in your site stylesheet) to customize paper warmth, ink density, or font families.

---

## 3. How to Add a New Genre (One-Line CSS Change)

1. Add one CSS rule block in the **GENRE COLOR-ACCENT SYSTEM** section of `newspaper.css`:

```css
.newspaper[data-genre="science"], .newspaper [data-genre="science"] { --accent: #3d5229; --accent-tint: rgba(61, 82, 41, 0.12); --accent-ink: #3d5229; }
```

2. Add `"science": { key: "science", label: "Science", mastheadLabel: "Science" }` to `GENRE_META` and `"science"` to `GENRE_ORDER` in `newspaper.js`.

---

## 4. How to Replace Placeholder Stories with Your Own

Replace the JSON array inside `<script type="application/json" class="newspaper-data">` (or pass `stories` to `FreeNewsChronicle.mount`). Each story object supports:

| Field | Required | Description |
|---|---|---|
| `title` | Yes | Main headline (rendered uppercase) |
| `deck` | Optional | Italic subheadline deck |
| `genre` | Yes | One of `general`, `tech`, `sports`, `business`, `stock-market`, `entertainment`, `finance` |
| `byline` | Optional | Small-caps author/desk credit |
| `dateline` | Optional | Italic city/date prefix (e.g., `"MANDI, Nov 29 —"`) |
| `date` | Optional | Displayed publication date |
| `pullQuote` | Optional | Italic pull quote inserted between paragraphs |
| `body` | Yes | Array of paragraph strings (or `\n\n`-separated string) |
| `isLead` | Optional | `true` forces a story into the multi-column lead slot |
| `isSpecial` | Optional | `true` adds the bordered `★ Special` seal |
