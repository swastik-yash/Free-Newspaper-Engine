/* ==========================================================================
   THE CHRONICLE — Vanilla JS Broadsheet Renderer & Filter
   - Namespaced under `window.FreeNewsChronicle` inside an IIFE
   - Zero global leaks, zero external libraries, zero emojis
   - Briefer single-page front digest with full-story, wire & sources modals
   ========================================================================== */
(function (root) {
  "use strict";

  var SVG_NS = "http://www.w3.org/2000/svg";

  var GENRE_META = {
    all: { key: "all", label: "All", mastheadLabel: "News" },
    general: { key: "general", label: "General", mastheadLabel: "General" },
    tech: { key: "tech", label: "Tech", mastheadLabel: "Technology" },
    sports: { key: "sports", label: "Sports", mastheadLabel: "Sports" },
    business: { key: "business", label: "Business", mastheadLabel: "Business" },
    "stock-market": { key: "stock-market", label: "Stock Market", mastheadLabel: "Stock Market" },
    entertainment: { key: "entertainment", label: "Entertainment", mastheadLabel: "Entertainment" },
    finance: { key: "finance", label: "Finance", mastheadLabel: "Finance" }
  };

  var GENRE_ORDER = ["all", "general", "tech", "sports", "business", "stock-market", "entertainment", "finance"];

  var DAILY_PUZZLES = [
    {
      prompt: "Charade: My first crosses oceans in a whisper of brass; my second is the printed line that carries it. What nine-letter instrument unites both?",
      clue: "Born of copper wire and Morse.",
      answer: "TELEGRAPH"
    },
    {
      prompt: "Riddle: I speak without a mouth and travel half the globe before breakfast; every morning edition prints my latest word. What am I?",
      clue: "Found beneath 'Latest' on page one.",
      answer: "A TELEGRAM"
    },
    {
      prompt: "Anagram: Rearrange the letters of 'PESTY SET' into an 8-letter word meaning the craft of arranging movable metal letters in a composing stick.",
      clue: "Type + sets.",
      answer: "TYPESETS"
    }
  ];

  var DAILY_THOUGHTS = [
    {
      quote: "A free press is the unsleeping sentinel of a republic's civic life.",
      author: "Editorial Maxim, Est. 1902"
    },
    {
      quote: "Verify twice in haste; print once for posterity.",
      author: "Composing Room Adage"
    },
    {
      quote: "Numbers inform the ledger, yet context illuminates the age.",
      author: "Chronicle Desk Notes"
    }
  ];

  function normalizeGenreKey(raw) {
    var val = String(raw || "general").trim().toLowerCase().replace(/[_\s]+/g, "-");
    if (val === "technology") return "tech";
    if (val === "stocks") return "stock-market";
    if (GENRE_META[val]) return val;
    return val || "general";
  }

  function genreDisplayLabel(key, overrideLabel) {
    if (overrideLabel && String(overrideLabel).trim()) {
      return String(overrideLabel).trim();
    }
    var meta = GENRE_META[key];
    if (meta) return meta.mastheadLabel;
    return key
      .split("-")
      .map(function (w) { return w ? w.charAt(0).toUpperCase() + w.slice(1) : ""; })
      .join(" ");
  }

  function possessiveCountry(country) {
    var clean = String(country || "India").trim();
    if (!clean) return "National";
    return /s$/i.test(clean) ? clean + "'" : clean + "'s";
  }

  function formatLongToday(dateObj) {
    var d = dateObj || new Date();
    try {
      return new Intl.DateTimeFormat("en-US", {
        weekday: "long",
        year: "numeric",
        month: "long",
        day: "numeric"
      }).format(d);
    } catch (_err) {
      return d.toDateString();
    }
  }

  function el(tag, className, textContent) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (textContent !== undefined && textContent !== null) {
      node.textContent = String(textContent);
    }
    return node;
  }

  function createSvgIcon(kind) {
    var svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("class", "np-ornament-svg");
    svg.setAttribute("aria-hidden", "true");
    var path = document.createElementNS(SVG_NS, "path");
    if (kind === "star") {
      path.setAttribute("d", "M12 2l2.6 6.2 6.7.6-5.1 4.4 1.6 6.6L12 16.3 6.2 19.8l1.6-6.6L2.7 8.8l6.7-.6z");
    } else if (kind === "scissors") {
      path.setAttribute(
        "d",
        "M9.6 6.8a3.2 3.2 0 1 0-1.9 2.9L10.3 12l-2.6 2.3a3.2 3.2 0 1 0 1.8 1.9l2.5-2.2 6.2 5.4h2.6l-7.1-6.2 7.1-6.2h-2.6l-6.2 5.4-2.4-2.1a3.2 3.2 0 0 0 0-3.5zM6.4 8.2a1.4 1.4 0 1 1 0-2.8 1.4 1.4 0 0 1 0 2.8zm0 10.4a1.4 1.4 0 1 1 0-2.8 1.4 1.4 0 0 1 0 2.8z"
      );
    } else if (kind === "cross") {
      path.setAttribute("d", "M10 3h4v7h7v4h-7v7h-4v-7H3v-4h7z");
    } else {
      path.setAttribute(
        "d",
        "M12 2c2.5 3.6 6.5 4.8 8 9-2.8.6-5-.3-6.5-1.8 0 4.2 1.2 7.8 3.5 11.8-2.2-1-3.8-2.2-5-4.3-1.2 2.1-2.8 3.3-5 4.3 2.3-4 3.5-7.6 3.5-11.8-1.5 1.5-3.7 2.4-6.5 1.8 1.5-4.2 5.5-5.4 8-9z"
      );
    }
    svg.appendChild(path);
    return svg;
  }

  function createInkBlotchesLayer() {
    var layer = el("div", "np-ink-blotches");
    layer.setAttribute("aria-hidden", "true");

    var spots = [
      {
        cls: "np-blotch-tl",
        vb: "0 0 180 140",
        paths: [
          { d: "M42 36c18-11 45-6 54 12 7 15 21 20 22 36 1 17-16 29-33 27-16-2-27 8-43 2-17-6-27-26-20-43 6-14 7-26 20-34z", fill: "#2e2012", op: "0.75" },
          { d: "M128 28a5 5 0 1 1-10 0 5 5 0 0 1 10 0z", fill: "#1a140c", op: "0.85" },
          { d: "M145 48a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0z", fill: "#1a140c", op: "0.8" }
        ]
      },
      {
        cls: "np-blotch-tr",
        vb: "0 0 150 150",
        paths: [
          { d: "M74 26c21-5 40 12 41 31 1 18-15 34-31 40-18 7-39 3-48-13-8-14-1-34 11-45 8-7 17-11 27-13z", fill: "#382614", op: "0.72" },
          { d: "M74 33c17-4 32 9 33 25 1 14-12 27-25 32-14 5-31 2-38-10-6-11-1-27 9-36 6-6 13-9 21-11z", fill: "none", stroke: "#2b1d0e", sw: "2.4", op: "0.55" },
          { d: "M30 98a4 4 0 1 1-8 0 4 4 0 0 1 8 0z", fill: "#1a140c", op: "0.8" }
        ]
      },
      {
        cls: "np-blotch-mid",
        vb: "0 0 130 160",
        paths: [
          { d: "M22 30c19-10 44 6 47 28 3 22-11 45-29 56-17 10-37 0-41-20-5-21 5-55 23-64z", fill: "#2d1f10", op: "0.7" },
          { d: "M84 112a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0z", fill: "#1a140c", op: "0.85" }
        ]
      },
      {
        cls: "np-blotch-br",
        vb: "0 0 180 135",
        paths: [
          { d: "M46 34c23-14 56-6 70 13 13 17 24 33 13 49-12 16-40 18-62 13-22-5-41-20-40-41 1-16 7-27 19-34z", fill: "#2e2012", op: "0.72" },
          { d: "M58 44c18-10 42-4 53 10 9 13 17 24 9 36-9 12-30 13-47 9-16-4-30-15-29-31 1-12 5-19 14-24z", fill: "none", stroke: "#1f150b", sw: "2", op: "0.5" },
          { d: "M148 36a4.5 4.5 0 1 1-9 0 4.5 4.5 0 0 1 9 0z", fill: "#1a140c", op: "0.85" }
        ]
      }
    ];

    spots.forEach(function (spot, sIdx) {
      var svg = document.createElementNS(SVG_NS, "svg");
      svg.setAttribute("viewBox", spot.vb);
      svg.setAttribute("class", spot.cls);
      var defs = document.createElementNS(SVG_NS, "defs");
      var flt = document.createElementNS(SVG_NS, "filter");
      var fid = "np-blotch-roughen-" + sIdx;
      flt.setAttribute("id", fid);
      flt.setAttribute("x", "-20%");
      flt.setAttribute("y", "-20%");
      flt.setAttribute("width", "140%");
      flt.setAttribute("height", "140%");
      var turb = document.createElementNS(SVG_NS, "feTurbulence");
      turb.setAttribute("type", "fractalNoise");
      turb.setAttribute("baseFrequency", "0.065");
      turb.setAttribute("numOctaves", "3");
      turb.setAttribute("seed", String(11 + sIdx * 7));
      turb.setAttribute("result", "noise");
      var disp = document.createElementNS(SVG_NS, "feDisplacementMap");
      disp.setAttribute("in", "SourceGraphic");
      disp.setAttribute("in2", "noise");
      disp.setAttribute("scale", "14");
      disp.setAttribute("xChannelSelector", "R");
      disp.setAttribute("yChannelSelector", "G");
      flt.appendChild(turb);
      flt.appendChild(disp);
      defs.appendChild(flt);
      svg.appendChild(defs);

      var grp = document.createElementNS(SVG_NS, "g");
      grp.setAttribute("filter", "url(#" + fid + ")");
      spot.paths.forEach(function (item) {
        var p = document.createElementNS(SVG_NS, "path");
        p.setAttribute("d", item.d);
        p.setAttribute("fill", item.fill || "none");
        if (item.stroke) {
          p.setAttribute("stroke", item.stroke);
          p.setAttribute("stroke-width", item.sw || "1.8");
        }
        if (item.op) p.setAttribute("opacity", item.op);
        grp.appendChild(p);
      });
      svg.appendChild(grp);
      layer.appendChild(svg);
    });

    return layer;
  }

  function offsetTextCitations(text, offset) {
    if (!offset) return String(text || "");
    return String(text || "").replace(/<sup>([\d,\s]+)<\/sup>|\[\[cite:([\d,\s]+)\]\]/gi, function (_m, g1, g2) {
      var nums = (g1 || g2 || "")
        .split(",")
        .map(function (s) { return parseInt(s.trim(), 10); })
        .filter(function (n) { return !isNaN(n) && n > 0; })
        .map(function (n) { return n + offset; });
      return nums.length ? "<sup>" + nums.join(",") + "</sup>" : "";
    });
  }

  function stripCitationsForBrief(text) {
    return String(text || "")
      .replace(/<sup>[\s\S]*?<\/sup>/gi, "")
      .replace(/\[\[cite:[^\]]*\]\]/gi, "")
      .replace(/\s+([.,;:!?])/g, "$1")
      .replace(/\s+/g, " ")
      .trim();
  }

  function truncateBriefText(text, maxChars) {
    var clean = stripCitationsForBrief(text);
    if (clean.length <= maxChars) return clean;
    var slice = clean.slice(0, maxChars);
    var periodIdx = slice.lastIndexOf(". ");
    if (periodIdx > maxChars * 0.45) {
      return slice.slice(0, periodIdx + 1).trim();
    }
    return slice.replace(/\s+\S*$/, "").trim() + "...";
  }

  function appendRichTextWithCitations(targetEl, rawText, onCiteClick) {
    var text = String(rawText || "");
    var tokenRe = /\[\[cite:([\d,\s]+)\]\]|<sup>([\d,\s]+)<\/sup>/gi;
    var lastIdx = 0;
    var match;

    while ((match = tokenRe.exec(text)) !== null) {
      if (match.index > lastIdx) {
        targetEl.appendChild(document.createTextNode(text.slice(lastIdx, match.index)));
      }
      var numsStr = match[1] || match[2] || "";
      var nums = numsStr
        .split(",")
        .map(function (s) { return parseInt(s.trim(), 10); })
        .filter(function (n) { return !isNaN(n) && n > 0; });

      if (nums.length > 0) {
        var sup = el("sup", "np-cite-sup");
        nums.forEach(function (num, idx) {
          if (idx > 0) sup.appendChild(document.createTextNode(","));
          var link = el("a", "np-cite-link", String(num));
          link.href = "#np-ref-" + num;
          link.setAttribute("aria-label", "Reference " + num);
          link.addEventListener("click", function (ev) {
            if (typeof onCiteClick === "function") {
              ev.preventDefault();
              onCiteClick(num);
            }
          });
          sup.appendChild(link);
        });
        targetEl.appendChild(sup);
      }
      lastIdx = tokenRe.lastIndex;
    }

    if (lastIdx < text.length) {
      targetEl.appendChild(document.createTextNode(text.slice(lastIdx)));
    }
  }

  function normalizeParagraphs(body) {
    if (Array.isArray(body)) {
      return body.map(function (p) { return String(p || "").trim(); }).filter(Boolean);
    }
    return String(body || "")
      .split(/\n\s*\n/)
      .map(function (p) { return p.trim(); })
      .filter(Boolean);
  }

  function renderChronicle(container, rawData) {
    if (!container) return null;
    var data = rawData || {};
    var mode = data.mode === "live" ? "live" : "showcase";
    var editions = data.editions || null;
    var simpleStories = Array.isArray(data.stories) ? data.stories : [];

    function getAvailableGenres() {
      if (mode === "live" && editions) {
        var keys = Object.keys(editions);
        var ordered = GENRE_ORDER.filter(function (k) { return k !== "all" && keys.indexOf(k) !== -1; });
        keys.forEach(function (k) {
          if (ordered.indexOf(k) === -1) ordered.push(k);
        });
        if (ordered.length > 1) {
          return ["all"].concat(ordered);
        }
        return ordered.length ? ordered : ["general"];
      }
      return GENRE_ORDER.slice();
    }

    var availableGenres = getAvailableGenres();

    function resolveInitialGenre() {
      var hashKey = normalizeGenreKey((root.location && root.location.hash || "").replace(/^#/, ""));
      if (root.location && root.location.hash && availableGenres.indexOf(hashKey) !== -1) {
        return hashKey;
      }
      var fallback = normalizeGenreKey(data.defaultGenre || data.activeGenre || availableGenres[0] || "general");
      if (availableGenres.indexOf(fallback) !== -1) return fallback;
      return availableGenres[0] || "general";
    }

    var state = {
      activeGenre: resolveInitialGenre(),
      lastTriggerEl: null,
      activeReferences: [],
      activeOverview: "",
      activeStories: []
    };

    container.classList.add("newspaper");
    container.innerHTML = "";
    container.appendChild(createInkBlotchesLayer());

    /* Masthead */
    var header = el("header", "np-masthead");
    var mastheadTitle = el("h1", "np-masthead-title", "THE CHRONICLE");
    header.appendChild(mastheadTitle);

    /* Three-part edition strip WITHOUT Volume and WITH Price: Free */
    var strip = el("div", "np-edition-strip");
    strip.appendChild(el("div", "np-edition-left", data.editionLeft || "Est. 1902"));
    var dateNode = el("div", "np-edition-center np-date");
    dateNode.textContent = formatLongToday(new Date());
    strip.appendChild(dateNode);
    strip.appendChild(el("div", "np-edition-right", data.priceLine || "Price: Free"));
    header.appendChild(strip);
    container.appendChild(header);

    /* Genre Filter Navigation Bar */
    var nav = el("nav", "np-nav");
    nav.setAttribute("aria-label", "Newspaper Sections");
    var navList = el("ul", "np-nav-list");
    navList.setAttribute("role", "tablist");
    nav.appendChild(navList);
    container.appendChild(nav);

    /* Concise Latest Telegrams Strip */
    var telegramStrip = el("section", "np-telegram-strip");
    telegramStrip.setAttribute("aria-label", "Latest Telegrams");
    var teleLabel = el("div", "np-telegram-label");
    teleLabel.appendChild(createSvgIcon("cross"));
    teleLabel.appendChild(el("span", "", "Latest Telegrams"));
    var teleBody = el("p", "np-telegram-body");
    var teleFullBtn = el("button", "np-read-more np-tele-toggle", "Full Wire");
    teleFullBtn.type = "button";
    teleFullBtn.hidden = true;
    telegramStrip.appendChild(teleLabel);
    telegramStrip.appendChild(teleBody);
    telegramStrip.appendChild(teleFullBtn);
    container.appendChild(telegramStrip);

    /* Main Broadsheet Body */
    var main = el("main", "np-main");
    container.appendChild(main);

    /* Compact Footer */
    var footer = el("footer", "np-footer");
    var brandWrap = el("div", "np-footer-brand");
    brandWrap.appendChild(createSvgIcon("leaf"));
    var pubName = data.publisherName || "The Chronicle Press";
    brandWrap.appendChild(el("span", "", "Printed & Published by " + pubName + " \u00B7 Price: Free \u00B7 Est. 1902"));
    var footerActions = el("div", "np-footer-actions");
    footer.appendChild(brandWrap);
    footer.appendChild(footerActions);
    container.appendChild(footer);

    /* Shared Modal Dialog (Story Reader / Wire / References / Almanac) */
    var modalBackdrop = el("div", "np-modal-backdrop");
    modalBackdrop.setAttribute("role", "dialog");
    modalBackdrop.setAttribute("aria-modal", "true");
    modalBackdrop.setAttribute("aria-labelledby", "np-modal-title");
    modalBackdrop.hidden = true;

    var modalSheet = el("article", "np-modal-sheet");
    modalBackdrop.appendChild(modalSheet);
    container.appendChild(modalBackdrop);

    function closeModal() {
      if (modalBackdrop.hidden) return;
      modalBackdrop.hidden = true;
      if (state.lastTriggerEl && typeof state.lastTriggerEl.focus === "function") {
        state.lastTriggerEl.focus();
      }
    }

    function setupModalFrame(kickerText, titleText, genreKey, triggerEl, isStoryModal) {
      state.lastTriggerEl = triggerEl || document.activeElement;
      modalSheet.setAttribute("data-genre", genreKey || state.activeGenre);
      modalSheet.classList.toggle("np-modal-sheet--story", Boolean(isStoryModal));
      modalSheet.innerHTML = "";

      var topBar = el("div", "np-modal-topbar");
      topBar.appendChild(el("span", "np-kicker", kickerText));
      var backBtn = el("button", "np-back-btn", "\u2190 Back to Front Page");
      backBtn.type = "button";
      backBtn.addEventListener("click", closeModal);
      topBar.appendChild(backBtn);
      modalSheet.appendChild(topBar);

      var mTitle = el("h2", "np-modal-headline", titleText);
      mTitle.id = "np-modal-title";
      modalSheet.appendChild(mTitle);

      modalBackdrop.hidden = false;
      backBtn.focus();
      return modalSheet;
    }

    function openReferencesModal(highlightNum, triggerEl) {
      var refs = state.activeReferences || [];
      setupModalFrame("Sources & Dispatches", "Press & Wire References (" + refs.length + ")", state.activeGenre, triggerEl);
      var wrap = el("div", "np-modal-refs");
      var ol = el("ol");
      refs.forEach(function (ref) {
        var li = el("li", highlightNum === ref.num ? "is-highlighted" : "");
        li.id = "np-ref-" + ref.num;
        li.appendChild(el("span", "np-ref-num", "[" + ref.num + "]"));
        if (ref.url) {
          var a = el("a", "", ref.title);
          a.href = ref.url;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          li.appendChild(a);
        } else {
          li.appendChild(document.createTextNode(ref.title));
        }
        if (ref.source) {
          li.appendChild(el("span", "np-ref-source", " \u2014 " + ref.source));
        }
        ol.appendChild(li);
      });
      wrap.appendChild(ol);
      modalSheet.appendChild(wrap);
      if (highlightNum) {
        var target = modalSheet.querySelector("#np-ref-" + highlightNum);
        if (target && target.scrollIntoView) {
          target.scrollIntoView({ behavior: "smooth", block: "center" });
        }
      }
    }

    function openWireModal(triggerEl) {
      setupModalFrame("Editorial Wire", "Latest Telegrams & Wire Summary", state.activeGenre, triggerEl);
      var body = el("div", "np-modal-body");
      var p = el("p");
      appendRichTextWithCitations(p, state.activeOverview, function (num) {
        openReferencesModal(num, triggerEl);
      });
      body.appendChild(p);
      modalSheet.appendChild(body);
    }

    function openAllDispatchesModal(triggerEl) {
      setupModalFrame("Edition Index", "All Dispatches in This Edition", state.activeGenre, triggerEl);
      var listWrap = el("div", "np-modal-refs");
      var ol = el("ol");
      state.activeStories.forEach(function (st, idx) {
        var li = el("li");
        li.appendChild(el("span", "np-ref-num", (idx + 1) + "."));
        var btn = el("button", "np-brief-title-btn", st.title);
        btn.type = "button";
        btn.addEventListener("click", function () {
          openStoryModal(st, state.activeReferences, triggerEl);
        });
        li.appendChild(btn);
        ol.appendChild(li);
      });
      listWrap.appendChild(ol);
      modalSheet.appendChild(listWrap);
    }

    function openExtrasModal(triggerEl) {
      var dayIdx = new Date().getDate();
      var puzzle = DAILY_PUZZLES[dayIdx % DAILY_PUZZLES.length];
      var thought = DAILY_THOUGHTS[dayIdx % DAILY_THOUGHTS.length];
      setupModalFrame("Almanac & Reader Corner", "Weather, Notices, Puzzle & Thought of the Day", state.activeGenre, triggerEl);

      var body = el("div", "np-modal-body");
      if (mode === "showcase") {
        body.appendChild(el("p", "", "Weather Report: Barometer 30.14 in., steady. Fair morning skies yielding to brisk westerly airs by dusk."));
        body.appendChild(el("p", "", "Letters to the Editor: Sir — Surely the tramway bell requires gentler cadence before seven o'clock in the morning. — A Citizen."));
        body.appendChild(el("p", "", "Classifieds — Situations Wanted: Experienced shorthand clerk, fluent in Pitman and ledger audit. Apply Box 41. | For Sale: Mahogany upright gramophone with twelve discs."));
      }
      body.appendChild(el("p", "", "Thought of the Day: \u201C" + thought.quote + "\u201D \u2014 " + thought.author));
      body.appendChild(el("p", "", "Word Puzzle: " + puzzle.prompt));

      var ansBtn = el("button", "np-puzzle-answer-btn", "Reveal Solution");
      ansBtn.type = "button";
      ansBtn.setAttribute("aria-expanded", "false");
      var ansText = el("p", "np-puzzle-answer", "Clue: " + puzzle.clue + " \u2014 Answer: " + puzzle.answer);
      ansText.hidden = true;
      ansBtn.addEventListener("click", function () {
        var show = ansText.hidden;
        ansText.hidden = !show;
        ansBtn.setAttribute("aria-expanded", show ? "true" : "false");
        ansBtn.textContent = show ? "Hide Solution" : "Reveal Solution";
      });
      body.appendChild(ansBtn);
      body.appendChild(ansText);
      modalSheet.appendChild(body);
    }

    function openStoryModal(story, references, triggerEl) {
      var genreKey = normalizeGenreKey(story.genre || state.activeGenre);
      setupModalFrame(genreDisplayLabel(genreKey, story.genreLabel), story.title, genreKey, triggerEl, true);

      if (story.deck) {
        modalSheet.appendChild(el("p", "np-deck", story.deck));
      }

      var byRow = el("div", "np-byline-row");
      byRow.appendChild(el("span", "np-byline", story.byline || "By Our Special Correspondent"));
      byRow.appendChild(el("span", "np-date-stamp", story.date || formatLongToday(new Date())));
      modalSheet.appendChild(byRow);

      var bodyWrap = el("div", "np-modal-body");
      var paragraphs = normalizeParagraphs(story.body);
      var pq = story.pullQuote ? String(story.pullQuote).trim() : "";

      paragraphs.forEach(function (paraText, idx) {
        var pEl = el("p");
        if (idx === 0 && story.dateline) {
          pEl.appendChild(el("span", "np-dateline-inline", story.dateline + " "));
        }
        appendRichTextWithCitations(pEl, paraText, function (num) {
          var modalRef = modalSheet.querySelector("#np-modal-ref-" + num);
          if (modalRef) modalRef.scrollIntoView({ behavior: "smooth", block: "center" });
        });
        bodyWrap.appendChild(pEl);

        if (pq && idx === 0) {
          bodyWrap.appendChild(el("blockquote", "np-pullquote", "\u201C" + pq + "\u201D"));
        }
      });

      if (Array.isArray(story.keyPoints) && story.keyPoints.length > 0) {
        var kpList = el("ul", "np-dispatch-points");
        story.keyPoints.forEach(function (pt) {
          var li = el("li");
          appendRichTextWithCitations(li, pt, function (num) {
            var modalRef = modalSheet.querySelector("#np-modal-ref-" + num);
            if (modalRef) modalRef.scrollIntoView({ behavior: "smooth", block: "center" });
          });
          kpList.appendChild(li);
        });
        bodyWrap.appendChild(kpList);
      }

      modalSheet.appendChild(bodyWrap);

      var activeRefs = Array.isArray(references) ? references : [];
      var citedSet = {};
      if (Array.isArray(story.citations) && story.citations.length > 0) {
        story.citations.forEach(function (n) { citedSet[n] = true; });
      }
      var storyRefs = activeRefs.filter(function (r) {
        return !Object.keys(citedSet).length || citedSet[r.num];
      });
      if (storyRefs.length > 0) {
        var rBox = el("div", "np-modal-refs");
        rBox.appendChild(el("h3", "np-modal-refs-title", "Sources & Wire References"));
        var ul = el("ul");
        storyRefs.forEach(function (ref) {
          var li = el("li");
          li.id = "np-modal-ref-" + ref.num;
          li.appendChild(el("span", "np-ref-num", "[" + ref.num + "]"));
          if (ref.url) {
            var a = el("a", "", ref.title);
            a.href = ref.url;
            a.target = "_blank";
            a.rel = "noopener noreferrer";
            li.appendChild(a);
          } else {
            li.appendChild(document.createTextNode(ref.title));
          }
          if (ref.source) {
            li.appendChild(el("span", "np-ref-source", " \u2014 " + ref.source));
          }
          ul.appendChild(li);
        });
        rBox.appendChild(ul);
        modalSheet.appendChild(rBox);
      }
    }

    modalBackdrop.addEventListener("click", function (ev) {
      if (ev.target === modalBackdrop) closeModal();
    });

    container.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && !modalBackdrop.hidden) {
        ev.preventDefault();
        closeModal();
      }
    });

    function buildStoryArticle(story, references, variantClass, extraClass) {
      var genreKey = normalizeGenreKey(story.genre || state.activeGenre);
      var article = el("article", "np-story " + variantClass + (extraClass ? " " + extraClass : ""));
      article.setAttribute("data-genre", genreKey);

      var metaTop = el("div", "np-story-meta-top");
      metaTop.appendChild(el("span", "np-kicker", genreDisplayLabel(genreKey, story.genreLabel)));
      if (story.isSpecial || variantClass === "np-story--lead") {
        var seal = el("span", "np-special-seal");
        seal.appendChild(createSvgIcon("star"));
        seal.appendChild(el("span", "", "Special"));
        metaTop.appendChild(seal);
      }
      article.appendChild(metaTop);

      var hBtn = el("button", "np-headline-btn");
      hBtn.type = "button";
      hBtn.appendChild(el(variantClass === "np-story--lead" ? "h2" : "h3", "np-headline", story.title));
      hBtn.addEventListener("click", function () {
        openStoryModal(story, references, hBtn);
      });
      article.appendChild(hBtn);

      if (variantClass === "np-story--lead" && story.deck) {
        article.appendChild(el("p", "np-deck", truncateBriefText(story.deck, 145)));
      }

      var byRow = el("div", "np-byline-row");
      byRow.appendChild(el("span", "np-byline", story.byline || "By Our Special Correspondent"));
      byRow.appendChild(el("span", "np-date-stamp", story.date || formatLongToday(new Date())));
      article.appendChild(byRow);

      var bodyClass = "np-story-body" + (variantClass === "np-story--lead" ? " np-has-dropcap" : "");
      var bodyDiv = el("div", bodyClass);
      var paragraphs = normalizeParagraphs(story.body);

      if (variantClass === "np-story--lead") {
        var leadDigest = truncateBriefText(paragraphs.slice(0, 2).join(" "), 215);
        var pLead = el("p");
        if (story.dateline) {
          pLead.appendChild(el("span", "np-dateline-inline", story.dateline + " "));
        }
        pLead.appendChild(document.createTextNode(leadDigest));
        bodyDiv.appendChild(pLead);

        if (story.pullQuote) {
          bodyDiv.appendChild(
            el("blockquote", "np-pullquote", "\u201C" + truncateBriefText(story.pullQuote, 96) + "\u201D")
          );
        }
      } else {
        var secSnippet = truncateBriefText(paragraphs[0] || story.deck || "", 115);
        var pSec = el("p");
        if (story.dateline) {
          pSec.appendChild(el("span", "np-dateline-inline", story.dateline + " "));
        }
        pSec.appendChild(document.createTextNode(secSnippet));
        bodyDiv.appendChild(pSec);
      }

      article.appendChild(bodyDiv);

      var readBtn = el("button", "np-read-more", "Read Full Story");
      readBtn.type = "button";
      readBtn.addEventListener("click", function () {
        openStoryModal(story, references, readBtn);
      });
      article.appendChild(readBtn);

      return article;
    }

    function createRuledBox(title, genreKey, buildBodyFn) {
      var box = el("section", "np-box");
      if (genreKey) box.setAttribute("data-genre", genreKey);
      var head = el("header", "np-box-header");
      head.appendChild(el("span", "", title));
      head.appendChild(createSvgIcon("fleuron"));
      box.appendChild(head);
      var body = el("div", "np-box-body");
      buildBodyFn(body);
      box.appendChild(body);
      return box;
    }

    function appendCompactSidebarBox(rail, genreKey, storiesForContext) {
      if (mode === "showcase") {
        var boxes = {
          "stock-market": {
            title: "Market Report",
            rows: [
              ["Consolidated Rail", "104 3/8", "+1/2"],
              ["Imperial Telegraph", "182 1/4", "+2 1/8"],
              ["Calcutta Jute", "76 5/8", "-3/8"]
            ],
            cols: ["Security", "Close", "Chg"]
          },
          finance: {
            title: "Rates & Exchange",
            rows: [
              ["Sterling / Rupee", "1s 6d", "Firm"],
              ["London / New York", "$4.865", "+0.002"],
              ["Bank Rate", "4.50%", "Steady"]
            ],
            cols: ["Item", "Rate", "Tone"]
          },
          sports: {
            title: "Scores & Fixtures",
            rows: [
              ["Bombay XI", "312 / 6", "Draw"],
              ["Calcutta Cup", "2 - 1", "Final"],
              ["Hooghly Eight", "18m 42s", "Record"]
            ],
            cols: ["Match", "Score", "Note"]
          },
          tech: {
            title: "Inventions",
            items: [
              "Short-wave beam holds steady 1,400 miles.",
              "Quartz clock drift under 0.1s daily."
            ]
          },
          entertainment: {
            title: "Theatre Listings",
            items: [
              "Royal Opera: Midnight Express, 8:15 PM.",
              "Empire Palace: Silent Orchestra Matinee."
            ]
          },
          business: {
            title: "Port Registry",
            items: [
              "SS Viceroy docks with 4,200t cargo.",
              "Port Trust clears electric gantry tenders."
            ]
          },
          general: {
            title: "Gazette Notices",
            items: [
              "Library hours extended until 10 PM.",
              "Evening post dispatch closes 6 PM."
            ]
          }
        };
        var spec = boxes[genreKey] || boxes.general;
        rail.appendChild(
          createRuledBox(spec.title, genreKey === "all" ? "general" : genreKey, function (body) {
            if (spec.rows) {
              var table = el("table", "np-ledger-table");
              var thead = el("thead");
              var htr = el("tr");
              spec.cols.forEach(function (c) { htr.appendChild(el("th", "", c)); });
              thead.appendChild(htr);
              table.appendChild(thead);
              var tbody = el("tbody");
              spec.rows.forEach(function (r) {
                var tr = el("tr");
                r.forEach(function (cell) { tr.appendChild(el("td", "", cell)); });
                tbody.appendChild(tr);
              });
              table.appendChild(tbody);
              body.appendChild(table);
            } else {
              var ul = el("ul", "np-numbered-list");
              spec.items.forEach(function (txt) { ul.appendChild(el("li", "", txt)); });
              body.appendChild(ul);
            }
          })
        );
      } else {
        var bullets = [];
        storiesForContext.forEach(function (st) {
          if (Array.isArray(st.keyPoints)) {
            st.keyPoints.forEach(function (kp) {
              if (bullets.length < 2) {
                bullets.push(truncateBriefText(kp, 82));
              }
            });
          }
        });
        if (bullets.length > 0) {
          rail.appendChild(
            createRuledBox("Key Highlights", state.activeGenre, function (body) {
              var ol = el("ol", "np-numbered-list");
              bullets.forEach(function (txt) { ol.appendChild(el("li", "", txt)); });
              body.appendChild(ol);
            })
          );
        }
      }

      var coupon = el("aside", "np-coupon");
      coupon.setAttribute("aria-label", "Edition Notice");
      var scissors = el("span", "np-coupon-scissors");
      scissors.setAttribute("aria-hidden", "true");
      scissors.appendChild(createSvgIcon("scissors"));
      coupon.appendChild(scissors);
      coupon.appendChild(el("div", "np-coupon-title", "Free Daily Dispatch"));
      coupon.appendChild(el("p", "np-coupon-copy", "Complimentary Edition \u00B7 Delivered Post Free."));
      rail.appendChild(coupon);
    }

    function renderActiveView() {
      var activeKey = state.activeGenre;
      var activeEdition = null;
      var activeCountry = data.country || "India";
      var activePossessive = data.countryPossessive || possessiveCountry(activeCountry);
      var stories = [];
      var overviewText = "";
      var references = [];

      if (mode === "live" && editions) {
        if (activeKey === "all") {
          var combined = [];
          var allRefs = [];
          var overviewSnippets = [];
          var refOffset = 0;
          availableGenres.forEach(function (gKey) {
            if (gKey === "all" || !editions[gKey]) return;
            var ed = editions[gKey];
            var edRefs = Array.isArray(ed.references) ? ed.references : [];
            if (ed.overview) {
              overviewSnippets.push(
                genreDisplayLabel(gKey, ed.genreLabel) + ": " + offsetTextCitations(ed.overview, refOffset)
              );
            }
            (ed.stories || []).forEach(function (s, idx) {
              if (idx < 3) {
                combined.push(
                  Object.assign({}, s, {
                    isLead: combined.length === 0,
                    body: normalizeParagraphs(s.body).map(function (p) { return offsetTextCitations(p, refOffset); }),
                    keyPoints: Array.isArray(s.keyPoints)
                      ? s.keyPoints.map(function (kp) { return offsetTextCitations(kp, refOffset); })
                      : [],
                    citations: Array.isArray(s.citations)
                      ? s.citations.map(function (n) { return n + refOffset; })
                      : []
                  })
                );
              }
            });
            edRefs.forEach(function (r) {
              allRefs.push(Object.assign({}, r, { num: r.num + refOffset }));
            });
            refOffset += edRefs.length;
          });
          stories = combined;
          overviewText = overviewSnippets.slice(0, 2).join(" ");
          references = allRefs;
        } else {
          activeEdition = editions[activeKey] || editions[Object.keys(editions)[0]];
          if (activeEdition) {
            activeCountry = activeEdition.country || activeCountry;
            activePossessive = activeEdition.countryPossessive || possessiveCountry(activeCountry);
            stories = activeEdition.stories || [];
            overviewText = activeEdition.overview || "";
            references = activeEdition.references || [];
          }
        }
      } else {
        stories = activeKey === "all"
          ? simpleStories.slice()
          : simpleStories.filter(function (s) { return normalizeGenreKey(s.genre) === activeKey; });
        overviewText = data.overview ||
          "Special wire dispatches report sweeping hydro-electric works, short-wave telegraph trials, steady port trade, and winter theatrical openings.";
        references = Array.isArray(data.references) ? data.references : [];
      }

      state.activeReferences = references;
      state.activeOverview = overviewText;
      state.activeStories = stories;

      /* Root genre & masthead title: THE COUNTRY CHRONICLE for General/All */
      var rootGenre = activeKey === "all" ? "general" : activeKey;
      container.setAttribute("data-genre", rootGenre);

      if (activeKey === "all" || activeKey === "general") {
        mastheadTitle.textContent = ("THE " + activeCountry + " CHRONICLE").toUpperCase();
      } else {
        var genreWord = genreDisplayLabel(activeKey, activeEdition && activeEdition.genreLabel).toUpperCase();
        mastheadTitle.textContent = ("THE " + activePossessive + " " + genreWord + " CHRONICLE").toUpperCase();
      }

      /* Update Nav Tabs (hide completely for single-topic live editions) */
      var navHadFocus = navList.contains(document.activeElement);
      navList.innerHTML = "";
      if (mode === "live" && availableGenres.length <= 1) {
        nav.hidden = true;
      } else {
        nav.hidden = false;
        availableGenres.forEach(function (gKey, tabIdx) {
          var li = el("li");
          li.setAttribute("role", "presentation");
          var meta = GENRE_META[gKey] || { key: gKey, label: genreDisplayLabel(gKey) };
          var btn = el("button", "np-nav-btn" + (gKey === activeKey ? " is-active" : ""));
          btn.type = "button";
          btn.setAttribute("role", "tab");
          btn.setAttribute("data-genre", gKey === "all" ? "general" : gKey);
          btn.setAttribute("aria-selected", gKey === activeKey ? "true" : "false");
          btn.setAttribute("aria-pressed", gKey === activeKey ? "true" : "false");
          btn.setAttribute("tabindex", gKey === activeKey ? "0" : "-1");
          btn.appendChild(el("span", "np-nav-swatch"));
          btn.appendChild(el("span", "", meta.label));
          btn.addEventListener("click", function () {
            switchGenre(gKey);
          });
          btn.addEventListener("keydown", function (ev) {
            var nextIdx = -1;
            if (ev.key === "ArrowRight") nextIdx = (tabIdx + 1) % availableGenres.length;
            else if (ev.key === "ArrowLeft") nextIdx = (tabIdx - 1 + availableGenres.length) % availableGenres.length;
            else if (ev.key === "Home") nextIdx = 0;
            else if (ev.key === "End") nextIdx = availableGenres.length - 1;
            if (nextIdx !== -1) {
              ev.preventDefault();
              switchGenre(availableGenres[nextIdx], true);
            }
          });
          li.appendChild(btn);
          navList.appendChild(li);
          if (navHadFocus && gKey === activeKey) {
            btn.focus();
          }
        });
      }

      /* Concise Latest Telegrams */
      var wireSource = overviewText || (stories.length > 0 ? (stories[0].deck || stories[0].title) : "");
      teleBody.textContent = truncateBriefText(wireSource, 138);
      if (stripCitationsForBrief(wireSource).length > 138) {
        teleFullBtn.hidden = false;
        teleFullBtn.onclick = function () { openWireModal(teleFullBtn); };
      } else {
        teleFullBtn.hidden = true;
      }

      /* Render Briefer Fit-to-Page 4-Column Broadsheet Grid */
      main.innerHTML = "";
      var grid = el("div", "np-grid");
      var primaryFlow = el("div", "np-primary-flow");
      var sidebarRail = el("aside", "np-sidebar-rail");
      sidebarRail.setAttribute("aria-label", "Briefs and Bulletins");

      if (stories.length > 0) {
        var leadIdx = 0;
        for (var k = 0; k < stories.length; k++) {
          if (stories[k].isLead) {
            leadIdx = k;
            break;
          }
        }
        var leadStory = stories[leadIdx];
        var remaining = stories.filter(function (_s, idx) { return idx !== leadIdx; });

        primaryFlow.appendChild(buildStoryArticle(leadStory, references, "np-story--lead", ""));

        /* Up to 3 secondary stories keep front page crisp and fit within one viewport */
        var secondaryStories = remaining.slice(0, 3);
        var briefStories = remaining.slice(3);

        var totalSec = secondaryStories.length;
        secondaryStories.forEach(function (st, idx) {
          var classes = [];
          if (totalSec === 1) {
            classes.push("is-span-3", "is-row-start", "is-row-end");
          } else if (totalSec === 2) {
            if (idx === 0) classes.push("is-span-2", "is-row-start");
            else classes.push("is-row-end");
          } else {
            if (idx === 0) classes.push("is-row-start");
            if (idx === 2) classes.push("is-row-end");
          }
          primaryFlow.appendChild(buildStoryArticle(st, references, "np-story--secondary", classes.join(" ")));
        });

        /* Column 4 Headline Briefs (clickable for full dispatch) */
        if (briefStories.length > 0) {
          var briefsSec = el("section", "np-briefs-section");
          briefsSec.setAttribute("data-genre", rootGenre);
          briefsSec.appendChild(el("h2", "np-briefs-heading", "Dispatches in Brief"));
          briefStories.slice(0, 3).forEach(function (bStory) {
            var item = el("div", "np-brief-item");
            var bBtn = el("button", "np-brief-title-btn", bStory.title);
            bBtn.type = "button";
            bBtn.addEventListener("click", function () {
              openStoryModal(bStory, references, bBtn);
            });
            item.appendChild(bBtn);
            briefsSec.appendChild(item);
          });
          if (briefStories.length > 3) {
            var moreBtn = el("button", "np-read-more", "All " + stories.length + " Dispatches");
            moreBtn.type = "button";
            moreBtn.addEventListener("click", function () {
              openAllDispatchesModal(moreBtn);
            });
            briefsSec.appendChild(moreBtn);
          }
          sidebarRail.appendChild(briefsSec);
        }
      } else {
        primaryFlow.appendChild(el("p", "", "No dispatches recorded for this section yet."));
      }

      appendCompactSidebarBox(sidebarRail, activeKey, stories);

      grid.appendChild(primaryFlow);
      grid.appendChild(sidebarRail);
      main.appendChild(grid);

      /* Footer Actions (References & Extras Modals keep front page compact) */
      footerActions.innerHTML = "";
      if (references && references.length > 0) {
        var refsBtn = el("button", "np-read-more", "Press Sources (" + references.length + ")");
        refsBtn.type = "button";
        refsBtn.addEventListener("click", function () {
          openReferencesModal(null, refsBtn);
        });
        footerActions.appendChild(refsBtn);
      }
      var extrasBtn = el("button", "np-read-more", mode === "showcase" ? "Almanac & Classifieds" : "Word Puzzle");
      extrasBtn.type = "button";
      extrasBtn.addEventListener("click", function () {
        openExtrasModal(extrasBtn);
      });
      footerActions.appendChild(extrasBtn);
    }

    function switchGenre(nextKey, preserveNavFocus) {
      var resolved = normalizeGenreKey(nextKey);
      if (availableGenres.indexOf(resolved) === -1) return;
      if (resolved === state.activeGenre) return;
      state.activeGenre = resolved;
      try {
        if (root.history && root.history.replaceState) {
          root.history.replaceState(null, "", "#" + resolved);
        } else if (root.location) {
          root.location.hash = "#" + resolved;
        }
      } catch (_err) {
        /* Ignore restricted sandbox frame hash errors */
      }
      main.classList.add("is-switching");
      root.setTimeout(function () {
        renderActiveView();
        main.classList.remove("is-switching");
        if (preserveNavFocus) {
          var activeTab = navList.querySelector('.np-nav-btn[aria-selected="true"]');
          if (activeTab) activeTab.focus();
        }
      }, 120);
    }

    if (root.addEventListener) {
      root.addEventListener("hashchange", function () {
        var hKey = normalizeGenreKey((root.location && root.location.hash || "").replace(/^#/, ""));
        if (availableGenres.indexOf(hKey) !== -1 && hKey !== state.activeGenre) {
          state.activeGenre = hKey;
          renderActiveView();
        }
      });
    }

    renderActiveView();
    return {
      switchGenre: switchGenre,
      closeModal: closeModal
    };
  }

  function autoInit() {
    var nodes = document.querySelectorAll(".newspaper");
    nodes.forEach(function (node) {
      if (node.getAttribute("data-np-mounted") === "true") return;
      var dataScript = node.querySelector("script.newspaper-data");
      var parsed = null;
      if (dataScript && dataScript.textContent) {
        try {
          parsed = JSON.parse(dataScript.textContent);
        } catch (_err) {
          parsed = null;
        }
      }
      if (!parsed && root.FreeNewsChronicleData) {
        parsed = root.FreeNewsChronicleData;
      }
      if (parsed) {
        node.setAttribute("data-np-mounted", "true");
        renderChronicle(node, parsed);
      }
    });
  }

  root.FreeNewsChronicle = {
    mount: renderChronicle,
    autoInit: autoInit
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", autoInit);
  } else {
    autoInit();
  }
})(typeof window !== "undefined" ? window : this);
