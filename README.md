# deck2pdf

Convert HTML decks (Claude Design, custom slide decks, anything using
`<section>` slides) to clean 16:9 PDFs — without losing background images,
without cropped elements, without dealing with browser print dialogs.

## Why this exists

Browser `Ctrl+P → Save as PDF` is unreliable for slide decks:
- Slides scaled with `transform: scale()` get reformatted on A4
- Shadow-DOM components (`<deck-stage>`) confuse the print engine
- Background images in inline `style="background-image: url(...)"` sometimes drop
- Cloudflare-obfuscated emails render as `[email protected]`

This tool sidesteps all of that. It launches headless Chromium at the
deck's native design size (default 1920×1080), navigates slide by slide,
captures pixel-perfect screenshots, and assembles them into a PDF.

## Install

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
```

## Usage

```bash
# From a Claude Design URL
python deck2pdf.py "https://019dd2e6-....claudeusercontent.com/v1/design/.../deck.html?t=..." -o zahid-travel.pdf

# From a local HTML file (with assets in same folder)
python deck2pdf.py ./my-deck/index.html -o my-deck.pdf

# Custom dimensions (e.g. 4:3 deck)
python deck2pdf.py ./deck.html --width 1440 --height 1080 -o deck.pdf

# Keep the downloaded assets after run (useful for debugging)
python deck2pdf.py "<url>" --keep-temp
```

## How it works

1. **Fetch** — if input is a URL, recursively downloads the HTML and every
   asset referenced in `src=`, `href=`, and `url(...)` (including those
   buried in inline `style` attributes and inside CSS files).
2. **Patch** — decodes Cloudflare email obfuscation (`__cf_email__` /
   `data-cfemail`) into plain `mailto:` links so emails render correctly
   when there's no internet during render.
3. **Render** — launches Playwright Chromium at design size, detects the
   slide structure (`<deck-stage>` web component or top-level `<section>`s),
   activates each slide in turn, and screenshots at 2× device scale.
4. **Assemble** — combines the screenshots into a PDF, one slide per page.

## Extending

See `CLAUDE.md` for the architecture and ideas for extensions you can ask
Claude Code to add (vector mode, watermarking, batch mode, n8n webhook…).
