#!/usr/bin/env python3
"""
deck2pdf — Convert HTML slide decks to 16:9 PDFs.

Handles Claude Design decks (deck-stage web component), generic <section>
decks, recursive asset discovery (including url() in inline styles and CSS),
and Cloudflare email obfuscation.

Usage:
    python deck2pdf.py <url-or-path> [-o output.pdf]
                       [--width 1920] [--height 1080]
                       [--scale 2] [--wait 2000]
                       [--keep-temp]
"""
from __future__ import annotations

import argparse
import http.server
import re
import shutil
import socketserver
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote


# ---- Asset discovery -------------------------------------------------------

# Three patterns cover everything we've seen in real decks:
#  - src="..." / href="..."   → standard tag attributes
#  - url('...') / url("...")   → CSS, including inline style="..."
ASSET_PATTERNS = [
    re.compile(r'(?:src|href)\s*=\s*"([^"#]+)"', re.IGNORECASE),
    re.compile(r"(?:src|href)\s*=\s*'([^'#]+)'", re.IGNORECASE),
    re.compile(r"url\(\s*['\"]?([^)'\"]+)['\"]?\s*\)"),
]

SCANNABLE_SUFFIXES = {".html", ".htm", ".css", ".svg", ".js"}


def is_url(s: str) -> bool:
    return s.startswith(("http://", "https://"))


def is_skip(s: str) -> bool:
    s = s.strip()
    if not s:
        return True
    if s.startswith(("data:", "#", "mailto:", "javascript:", "tel:", "blob:")):
        return True
    # JS-template fragments accidentally caught by the url(...) regex
    if any(c in s for c in "+<>`$\n\r"):
        return True
    if "${" in s or "{{" in s:
        return True
    # Cloudflare email-protection — handled by the patcher, not a real asset
    if "/cdn-cgi/l/email-protection" in s:
        return True
    return False


def fetch_to_dir(url: str, out_dir: Path) -> Path:
    """Download `url` and recursively all referenced assets into `out_dir`.

    Auth tokens in the source URL's query string are propagated to all child
    fetches under the same origin (Claude Design serves assets behind tokens).
    Returns the path to the downloaded entry HTML file.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    base_token_query = parsed.query  # propagate to siblings on same origin

    visited: set[str] = set()
    entry_path = out_dir / "index.html"
    queue: list[tuple[str, Path]] = [(url, entry_path)]

    print(f"📥 Fetching from {origin}{parsed.path}")
    while queue:
        u, target = queue.pop(0)
        # Strip query for dedup key (we may add the token back to fetch)
        key = u.split("?", 1)[0]
        if key in visited:
            continue
        visited.add(key)

        # Add token if same-origin and missing
        fetch_url = u
        p = urlparse(u)
        if (
            p.netloc == parsed.netloc
            and not p.query
            and base_token_query
        ):
            fetch_url = f"{u}?{base_token_query}"

        try:
            req = urllib.request.Request(
                fetch_url,
                headers={"User-Agent": "deck2pdf/1.0"},
            )
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
        except Exception as e:
            print(f"  ⚠️  {target.name}: {e}")
            continue

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        rel = target.relative_to(out_dir)
        print(f"  ✓ {rel} ({len(data):,} bytes)")

        # Scan text-like assets for nested references
        if target.suffix.lower() not in SCANNABLE_SUFFIXES:
            continue
        try:
            text = data.decode("utf-8", errors="ignore")
        except UnicodeDecodeError:
            continue

        for pattern in ASSET_PATTERNS:
            for m in pattern.finditer(text):
                asset = m.group(1).strip()
                if is_skip(asset):
                    continue
                # Strip query/fragment for local path; keep for fetch
                clean_asset = asset.split("?", 1)[0].split("#", 1)[0]
                if not clean_asset:
                    continue
                full_url = urljoin(u, clean_asset)
                # Only follow same-origin assets (and external CDN images
                # are downloaded by Chromium directly during render).
                if urlparse(full_url).netloc != parsed.netloc:
                    continue
                local_rel = unquote(clean_asset).lstrip("/")
                local_path = (target.parent / local_rel).resolve()
                # Keep paths inside out_dir
                try:
                    local_path.relative_to(out_dir.resolve())
                except ValueError:
                    local_path = out_dir / local_rel
                if full_url.split("?", 1)[0] not in visited:
                    queue.append((full_url, local_path))

    return entry_path


# ---- Source patches --------------------------------------------------------

CF_EMAIL_RE = re.compile(
    r'<a[^>]*class="__cf_email__"[^>]*data-cfemail="([0-9a-fA-F]+)"[^>]*>'
    r"[^<]*</a>"
)


def fix_cloudflare_emails(html_path: Path) -> int:
    """Replace Cloudflare-obfuscated email tags with plain mailto links."""
    text = html_path.read_text(encoding="utf-8")

    def decode(m: re.Match) -> str:
        hex_str = m.group(1)
        key = int(hex_str[:2], 16)
        email = "".join(
            chr(int(hex_str[i : i + 2], 16) ^ key)
            for i in range(2, len(hex_str), 2)
        )
        return f'<a href="mailto:{email}">{email}</a>'

    new_text, n = CF_EMAIL_RE.subn(decode, text)
    if n:
        html_path.write_text(new_text, encoding="utf-8")
        print(f"🔧 Decoded {n} Cloudflare-obfuscated email{'s' if n != 1 else ''}")
    return n


# ---- Render ----------------------------------------------------------------


def _start_local_server(serve_dir: Path) -> tuple[socketserver.TCPServer, int]:
    """Serve `serve_dir` over HTTP on a free localhost port.

    Babel-standalone fetches `.jsx` files via XMLHttpRequest, which the
    browser blocks under `file://` origin with `origin null`. Serving via
    `http://localhost:PORT` makes the XHR same-origin and unblocks JSX
    transpilation (and therefore any React phone mockups in the deck).
    """
    serve_dir_str = str(serve_dir)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=serve_dir_str, **kwargs)

        def log_message(self, format, *args):
            # Silence the per-request logging — we have our own output.
            pass

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def export_pdf(
    html_path: Path,
    output_path: Path,
    width: int = 1920,
    height: int = 1080,
    scale: int = 2,
    wait_ms: int = 2000,
) -> None:
    """Render the deck via Playwright and combine slide screenshots into a PDF."""
    from playwright.sync_api import sync_playwright
    from PIL import Image

    html_path = html_path.resolve()
    output_path = output_path.resolve()

    # Serve the deck's directory via a local HTTP server so that
    # in-browser Babel can XHR-fetch the .jsx sources (which file:// blocks).
    serve_dir = html_path.parent
    httpd, port = _start_local_server(serve_dir)
    page_url = f"http://127.0.0.1:{port}/{html_path.name}"

    print(f"🎨 Rendering at {width}×{height} (×{scale} DPR) via {page_url}")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(
                viewport={"width": width, "height": height},
                device_scale_factor=scale,
            )
            page = ctx.new_page()
            page.goto(page_url, wait_until="networkidle", timeout=60000)

            # Let fonts and any web components settle
            try:
                page.evaluate("document.fonts.ready")
            except Exception:
                pass
            page.wait_for_timeout(wait_ms)

            # Wait for Babel-transpiled React mounts (phone mockups, etc.)
            # to populate their target slots. Claude Design decks mount
            # React roots into `.phone-slot` (or similar) divs after
            # `<script type="text/babel">` blocks transpile, which is
            # async and slow with @babel/standalone. Screenshotting before
            # this finishes yields empty phone frames.
            try:
                page.wait_for_function(
                    """() => {
                        const slots = document.querySelectorAll(
                            '.phone-slot, [data-phone-slot], [data-react-mount]'
                        );
                        if (slots.length === 0) return true;
                        return [...slots].every((s) => s.children.length > 0);
                    }""",
                    timeout=20000,
                )
            except Exception:
                print("   ⚠️  Some React mount slots remained empty after 20s")
            # Small extra wait so any in-mount transitions (typing dots,
            # fades) settle before we start navigating slides.
            page.wait_for_timeout(800)

            has_deck_stage = page.evaluate(
                "!!(window.customElements && customElements.get('deck-stage'))"
            )
            if has_deck_stage:
                sections = page.query_selector_all("deck-stage > section")
                mode = "deck-stage"
            else:
                sections = page.query_selector_all("body > section")
                if not sections:
                    sections = page.query_selector_all("section")
                mode = "section"

            total = len(sections)
            if total == 0:
                print("❌ No <section> slides found in the document.")
                browser.close()
                sys.exit(2)
            print(f"   Detected {total} slides ({mode} mode)")

            images = []
            for i in range(total):
                if has_deck_stage:
                    # Activate slide i; deactivate the rest
                    page.evaluate(
                        """(idx) => {
                            const stage = document.querySelector('deck-stage');
                            const slides = stage.querySelectorAll(':scope > section');
                            slides.forEach((s, k) => {
                                if (k === idx) s.setAttribute('data-deck-active', '');
                                else s.removeAttribute('data-deck-active');
                            });
                        }""",
                        i,
                    )
                    # Conservative wait for any transitions (longer than
                    # 800ms because slides with React phone mockups need
                    # React to reconcile after the slide becomes visible).
                    page.wait_for_timeout(1200)
                else:
                    sections[i].scroll_into_view_if_needed()
                    page.wait_for_timeout(300)

                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
                    tmp = Path(f.name)
                try:
                    page.screenshot(
                        path=str(tmp),
                        clip={"x": 0, "y": 0, "width": width, "height": height},
                    )
                    # Keep at native captured resolution.
                    img = Image.open(tmp).convert("RGB")
                    images.append(img.copy())
                finally:
                    tmp.unlink(missing_ok=True)
                print(f"   ✓ slide {i + 1}/{total}")

            browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()

    # Resolution = 72 * scale keeps the PDF page at the same physical size
    # (1920×1080 pt) while embedding higher-density raster pixels, so
    # zooming in stays sharp.
    images[0].save(
        str(output_path),
        save_all=True,
        append_images=images[1:],
        format="PDF",
        resolution=72.0 * scale,
        quality=95,
    )
    size_mb = output_path.stat().st_size / 1024 / 1024
    print(f"\n✅ {output_path}  ({size_mb:.2f} MB, {len(images)} pages)")


# ---- CLI -------------------------------------------------------------------


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Convert HTML slide decks to 16:9 PDFs.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("input", help="URL of the deck or path to local HTML file")
    ap.add_argument("-o", "--output", default="deck.pdf", help="Output PDF path")
    ap.add_argument("--width", type=int, default=1920, help="Slide width in px")
    ap.add_argument("--height", type=int, default=1080, help="Slide height in px")
    ap.add_argument("--scale", type=int, default=2, help="Device scale factor")
    ap.add_argument(
        "--wait", type=int, default=2000, help="Initial render wait (ms)"
    )
    ap.add_argument(
        "--keep-temp",
        action="store_true",
        help="Keep downloaded HTML/assets after rendering",
    )
    args = ap.parse_args()

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)

    if is_url(args.input):
        tmp = Path(tempfile.mkdtemp(prefix="deck2pdf_"))
        try:
            html = fetch_to_dir(args.input, tmp)
            fix_cloudflare_emails(html)
            export_pdf(html, output, args.width, args.height, args.scale, args.wait)
            if args.keep_temp:
                print(f"\n💾 Kept temp assets at {tmp}")
        finally:
            if not args.keep_temp:
                shutil.rmtree(tmp, ignore_errors=True)
    else:
        html = Path(args.input).resolve()
        if not html.exists():
            print(f"❌ File not found: {html}")
            sys.exit(1)
        fix_cloudflare_emails(html)
        export_pdf(html, output, args.width, args.height, args.scale, args.wait)


if __name__ == "__main__":
    main()
