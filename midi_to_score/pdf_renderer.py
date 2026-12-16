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
    subtitle: str = "",
    author: str = "",
    scale: int = 39,
    musescore_style: bool = True,
) -> Path:
    """Render a MusicXML file to an A4 PDF via Verovio (Leland font) and headless Edge/Chrome."""
    try:
        import verovio
    except ImportError as exc:
        raise RuntimeError(
            "PDF rendering requires 'verovio' (install with: pip install verovio)."
        ) from exc

    browser = _find_browser()
    if browser is None:
        raise RuntimeError("Could not find Microsoft Edge or Chrome to convert SVG pages to PDF.")

    import html as html_lib
    import xml.etree.ElementTree as ET

    # Pull title/subtitle/author from MusicXML when not explicitly passed.
    if musescore_style:
        try:
            root = ET.parse(str(musicxml_path)).getroot()
            if title == "Piano Score":
                wt = root.findtext("./work/work-title") or root.findtext("./movement-title")
                if wt:
                    title = wt.strip()
            if not subtitle:
                for cr in root.findall("./credit"):
                    if cr.findtext("credit-type") == "subtitle":
                        sub_txt = cr.findtext("credit-words")
                        if sub_txt:
                            subtitle = sub_txt.strip()
                            break
            if not author:
                comp = root.findtext("./identification/creator[@type='composer']") or ""
                arr = root.findtext("./identification/creator[@type='arranger']") or ""
                author = " · ".join(part.strip() for part in (comp, arr) if part and part.strip())
        except Exception:
            pass

    tk = verovio.toolkit()
    tk.setOptions(
        {
            "font": "Leland" if musescore_style else "Leipzig",
            "pageWidth": 2100,
            "pageHeight": 2740 if musescore_style else 2970,
            "pageMarginLeft": 110,
            "pageMarginRight": 110,
            "pageMarginTop": 60 if musescore_style else 100,
            "pageMarginBottom": 80,
            "scale": scale,
            "spacingSystem": 8 if musescore_style else 4,
            "spacingStaff": 12,
            "breaks": "auto",
            "breaksNoWidow": True,
            "adjustPageHeight": False,
            "header": "none" if musescore_style else "auto",
            "footer": "none",
        }
    )
    tk.loadFile(str(musicxml_path))
    pages = tk.getPageCount()

    svg_divs = []
    for page in range(1, pages + 1):
        svg = tk.renderToSVG(page)
        if musescore_style:
            if page == 1:
                header_html = (
                    '<div class="ms-header">'
                    f'<div class="ms-title">{html_lib.escape(title)}</div>'
                    + (f'<div class="ms-subtitle">{html_lib.escape(subtitle)}</div>' if subtitle else "")
                    + (f'<div class="ms-author">{html_lib.escape(author)}</div>' if author else "")
                    + "</div>"
                )
            else:
                align = "left" if page % 2 == 0 else "right"
                header_html = f'<div class="ms-pagenum ms-pagenum-{align}">{page}</div>'
            svg_divs.append(f'<div class="page ms-page">{header_html}<div class="ms-music">{svg}</div></div>')
        else:
            svg_divs.append(f'<div class="page">{svg}</div>')

    html = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><style>"
        "@page { size: A4 portrait; margin: 0; }"
        "html, body { margin: 0; padding: 0; background: #fff; "
        "font-family: 'Edwin', 'Georgia', 'Times New Roman', serif; color: #000; }"
        ".page { width: 210mm; height: 297mm; page-break-after: always; overflow: hidden; "
        "box-sizing: border-box; display: flex; flex-direction: column; align-items: stretch; }"
        ".page:last-child { page-break-after: auto; }"
        ".ms-page { padding: 11mm 0 8mm 0; }"
        ".ms-header { padding: 2mm 11mm 1mm 11mm; flex: 0 0 auto; }"
        ".ms-title { text-align: center; font-size: 22pt; font-weight: 400; line-height: 1.15; margin: 0; }"
        ".ms-subtitle { text-align: center; font-size: 11.5pt; font-weight: 400; line-height: 1.25; margin-top: 1.5mm; }"
        ".ms-author { text-align: right; font-size: 10pt; font-weight: 400; line-height: 1.2; margin-top: 2mm; }"
        ".ms-pagenum { padding: 0 11mm 1mm 11mm; font-size: 10.5pt; font-weight: 700; flex: 0 0 auto; }"
        ".ms-pagenum-left { text-align: left; }"
        ".ms-pagenum-right { text-align: right; }"
        ".ms-music { flex: 1 1 auto; min-height: 0; display: flex; align-items: flex-start; justify-content: center; }"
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
