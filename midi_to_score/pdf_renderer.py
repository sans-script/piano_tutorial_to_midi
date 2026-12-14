"""Optional MusicXML-to-PDF engraving helper using Verovio and headless Chromium/Edge."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def _find_browser() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    for name in ("msedge", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def render_pdf(
    musicxml_path: str | Path,
    pdf_path: str | Path,
    title: str = "Piano Score",
    scale: int = 40,
) -> Path:
    """Render a MusicXML file to an A4 PDF via Verovio and headless Edge/Chrome."""
    try:
        import verovio
    except ImportError as exc:
        raise RuntimeError(
            "PDF rendering requires 'verovio' (install with: pip install verovio)."
        ) from exc

    browser = _find_browser()
    if browser is None:
        raise RuntimeError("Could not find Microsoft Edge or Chrome to convert SVG pages to PDF.")

    tk = verovio.toolkit()
    tk.setOptions(
        {
            "pageWidth": 2100,
            "pageHeight": 2970,
            "pageMarginLeft": 100,
            "pageMarginRight": 100,
            "pageMarginTop": 100,
            "pageMarginBottom": 100,
            "scale": scale,
            "breaks": "auto",
            "breaksNoWidow": True,
            "adjustPageHeight": False,
            "header": "auto",
            "footer": "none",
        }
    )
    tk.loadFile(str(musicxml_path))
    pages = tk.getPageCount()

    svg_divs = []
    for page in range(1, pages + 1):
        svg = tk.renderToSVG(page)
        if page == 1 and title:
            svg = svg.replace(
                f'<tspan font-size="405px">{title}</tspan>',
                f'<tspan font-size="560px" font-weight="bold">{title}</tspan>',
            )
        svg_divs.append(f'<div class="page">{svg}</div>')

    html = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><style>"
        "@page { size: A4 portrait; margin: 0; }"
        "html, body { margin: 0; padding: 0; background: #fff; }"
        ".page { width: 210mm; height: 297mm; page-break-after: always; overflow: hidden; "
        "display: flex; align-items: flex-start; justify-content: center; }"
        ".page:last-child { page-break-after: auto; }"
        ".page svg { width: 100%; height: 100%; display: block; }"
        f"</style></head><body>{''.join(svg_divs)}</body></html>"
    )

    out_pdf = Path(pdf_path).resolve()
    with tempfile.TemporaryDirectory() as tmp_dir:
        html_file = Path(tmp_dir) / "score.html"
        html_file.write_text(html, encoding="utf-8")
        subprocess.run(
            [
                browser,
                "--headless",
                "--disable-gpu",
                "--no-pdf-header-footer",
                f"--print-to-pdf={out_pdf}",
                html_file.as_uri(),
            ],
            check=True,
        )
    return out_pdf
