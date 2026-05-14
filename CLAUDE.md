# CLAUDE.md — deck2pdf

## Context

This project converts HTML slide decks (primarily from Claude Design, but
also generic HTML decks) into 16:9 PDFs. It exists because browser print
dialogs mangle decks that use scaled web components or `<deck-stage>`.

The maintainer (Julien, CEO of Messaging Me) uses this for client decks —
Ornikar, Effy, Petit Bateau, Gan Prévoyance, etc. Reliability matters more
than feature breadth: a broken PDF means a broken meeting.

## Architecture

Single-file CLI in `deck2pdf.py` with three logical phases:

1. **`fetch_to_dir(url, out_dir)`** — recursive asset downloader.
   Discovers assets via three regex patterns covering `src=`, `href=`, and
   `url(...)` (the last one matches both inline `style="..."` attributes
   and contents of `.css` files). Auth tokens in the query string of the
   source URL are propagated to all child fetches.

2. **`fix_cloudflare_emails(html_path)`** — replaces
   `<a class="__cf_email__" data-cfemail="...">[email protected]</a>` with
   plain mailto links. The decode is XOR with the first byte as key.

3. **`export_pdf(html_path, ...)`** — Playwright-based renderer.
   - Loads `file://` URL.
   - Waits for `document.fonts.ready` and a configurable delay.
   - Detects `<deck-stage>` web component; if present, navigates
     slide-by-slide by setting `data-deck-active` on each `<section>` in
     turn. Falls back to scrolling through top-level `<section>` elements.
   - Screenshots at 2× device scale factor for sharpness.
   - Combines via Pillow into a multi-page PDF.

## Key design decisions

- **Raster, not vector.** `page.pdf()` produces vector output but breaks
  on Shadow DOM and `transform: scale()`. Screenshots always work and
  look sharp at 2× DPR. If a vector path is added later, keep raster as
  default.
- **One file.** Easier to iterate, copy, and ship. Split into modules
  only when the logic genuinely warrants it.
- **No browser automation tooling beyond Playwright.** No Selenium,
  Cypress, or webdriver — Playwright covers everything we need.

## Common commands

```bash
# Activate venv
source .venv/bin/activate

# Run
python deck2pdf.py <url-or-path> -o out.pdf

# Iterate quickly with cached assets
python deck2pdf.py <url> --keep-temp     # prints temp dir path
python deck2pdf.py <printed-temp-dir>/index.html -o out.pdf
```

## Known limitations / next steps

Things you might be asked to fix or add:

- **Slide content overflow.** When source HTML has `<section>` content
  taller than the design height, Chromium clips it via `overflow:hidden`.
  Could detect this and warn, or auto-extend page height per slide.
- **Vector mode** (`--mode vector`). Use `page.pdf()` after stripping
  the deck-stage component and inlining a print-friendly stylesheet.
  Harder than it sounds — keep raster as default.
- **Batch mode.** Watch a directory or accept a JSON list of decks
  (useful when generating client variants from a template).
- **n8n / webhook trigger.** POST a URL, get a PDF back. Lightweight
  Flask or FastAPI wrapper around `export_pdf()`.
- **Watermarking** for draft client decks.
- **Speaker notes export.** Claude Design decks include a
  `<script type="application/json" id="speaker-notes">` — could append
  notes pages or export a separate notes doc.
- **Authoring helper.** Generate a CLAUDE.md / project skeleton for new
  decks so Julien starts faster on each new client.

## Patterns that already work — don't break them

- The deck-stage detection: query for `customElements.get('deck-stage')`
  is more reliable than checking for the element itself, because the
  element exists in the DOM before the component upgrades.
- The recursive asset queue dedupes by URL, which keeps it fast and
  avoids infinite loops on circular CSS imports.
- The 800ms delay between slide navigations is conservative on purpose —
  some slides have CSS animations that haven't settled at 400ms.

## Out of scope

- Editing decks (this is read-only).
- Hosting / serving decks (use Vercel or static hosting separately).
- Branding / templating new decks (that's Claude Design's job, not this).
