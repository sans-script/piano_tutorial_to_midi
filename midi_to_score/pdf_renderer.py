"""Optional MusicXML-to-PDF engraving helper using Verovio and headless Chromium/Edge."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET


_SVG_NS = "http://www.w3.org/2000/svg"
_XLINK_NS = "http://www.w3.org/1999/xlink"


def _extend_final_measure_to_margin(svg: str, default_right_x: int = 18600) -> str:
    """Extend only the trailing staff lines and final barline of the last measure to the right margin.

    This preserves natural note spacing across all measures while visually aligning
    the last system with the rest of the page.
    """
    ET.register_namespace("", _SVG_NS)
    ET.register_namespace("xlink", _XLINK_NS)
    root = ET.fromstring(svg)
    ns = {"s": _SVG_NS}
    systems = root.findall(".//s:g[@class='system']", ns)
    if not systems:
        return svg

    def _staff_end_x(measure_el: ET.Element) -> int | None:
        ends: list[int] = []
        for staff in measure_el.findall("./s:g[@class='staff']", ns):
            for path in staff.findall("./s:path", ns):
                m = re.match(r"^M\d+\s+\d+\s+L(\d+)\s+\d+$", path.get("d", ""))
                if m:
                    ends.append(int(m.group(1)))
        return max(ends) if ends else None

    target_x = default_right_x
    if len(systems) > 1:
        upper_ends = []
        for sys_el in systems[:-1]:
            measures = sys_el.findall("./s:g[@class='measure']", ns)
            if measures:
                end = _staff_end_x(measures[-1])
                if end is not None:
                    upper_ends.append(end)
        if upper_ends:
            target_x = max(upper_ends)

    last_measures = systems[-1].findall("./s:g[@class='measure']", ns)
    if not last_measures:
        return svg
    last_m = last_measures[-1]
    cur_end = _staff_end_x(last_m)
    if cur_end is None or target_x - cur_end <= 50:
        return svg

    dx = target_x - cur_end
    for staff in last_m.findall("./s:g[@class='staff']", ns):
        for path in staff.findall("./s:path", ns):
            d = path.get("d", "")
            m = re.match(r"^(M\d+\s+\d+\s+L)\d+(\s+\d+)$", d)
            if m:
                path.set("d", f"{m.group(1)}{target_x}{m.group(2)}")

    barlines = last_m.findall("./s:g[@class='barLine']", ns)
    if barlines:
        bl = barlines[-1]
        prev_tf = bl.get("transform", "").strip()
        bl.set("transform", f"translate({dx}, 0) {prev_tf}".strip())

    return ET.tostring(root, encoding="unicode")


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


def _format_author_lines(composer: str, arranger: str) -> list[str]:
    lines: list[str] = []
    if composer:
        c = composer.strip()
        lines.append(c if c.lower().startswith("music by") else f"Music by {c}")
    if arranger:
        a = arranger.strip()
        if a.lower().startswith("arranged by"):
            lines.append(a)
        elif a.lower().startswith("arr."):
            lines.append("Arranged by " + a[4:].strip())
        else:
            lines.append(f"Arranged by {a}")
    return lines


def render_pdf(
    musicxml_path: str | Path,
    pdf_path: str | Path,
    title: str = "Piano Score",
    subtitle: str = "",
    author: str = "",
    scale: int = 40,
    musescore_style: bool = True,
    bars_per_system: int | None = 5,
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

    has_encoded_breaks = False
    author_lines: list[str] = [line.strip() for line in author.splitlines() if line.strip()] if author else []

    try:
        root = ET.parse(str(musicxml_path)).getroot()
        has_encoded_breaks = (
            root.find(".//print[@new-system='yes']") is not None
            or root.find(".//print[@new-page='yes']") is not None
        )
        if musescore_style:
            if title == "Piano Score":
                wt = root.findtext("./work/work-title") or root.findtext("./movement-title")
                if wt:
                    title = wt.strip()
            if not subtitle:
                subs = [
                    cr.findtext("credit-words").strip()
                    for cr in root.findall("./credit")
                    if cr.findtext("credit-type") == "subtitle" and cr.findtext("credit-words")
                ]
                if subs:
                    subtitle = "\n".join(subs)
            if not author_lines:
                comp = root.findtext("./identification/creator[@type='composer']") or ""
                arr = root.findtext("./identification/creator[@type='arranger']") or ""
                author_lines = _format_author_lines(comp, arr)
    except Exception:
        pass

    subtitle_lines = [line.strip() for line in subtitle.splitlines() if line.strip()] if subtitle else []

    tk = verovio.toolkit()
    tk.setOptions(
        {
            "font": "Leland" if musescore_style else "Leipzig",
            "pageWidth": 2100,
            "pageHeight": 2440 if musescore_style else 2970,
            "pageMarginLeft": 120,
            "pageMarginRight": 120,
            "pageMarginTop": 35 if musescore_style else 100,
            "pageMarginBottom": 50,
            "scale": scale,
            "spacingStaff": 10,
            "spacingSystem": 13 if musescore_style else 4,
            "spacingLinear": 0.35,
            "spacingNonLinear": 0.45,
            "minLastJustification": 0.5 if musescore_style else 0.8,
            "systemMaxPerPage": 5 if musescore_style else 0,
            "breaks": "encoded" if (musescore_style and has_encoded_breaks) else "auto",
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
        if musescore_style and page == pages:
            svg = _extend_final_measure_to_margin(svg, default_right_x=21000 - 2400)
        if musescore_style:
            if page == 1:
                sub_html = "".join(
                    f'<div class="ms-subtitle">{html_lib.escape(line)}</div>' for line in subtitle_lines
                )
                auth_html = "".join(
                    f'<div class="ms-author-line">{html_lib.escape(line)}</div>' for line in author_lines
                )
                header_html = (
                    '<div class="ms-header">'
                    f'<div class="ms-title">{html_lib.escape(title)}</div>'
                    + sub_html
                    + (f'<div class="ms-author">{auth_html}</div>' if auth_html else "")
                    + "</div>"
                )
            else:
                align = "left" if page % 2 == 0 else "right"
                header_html = f'<div class="ms-pagenum ms-pagenum-{align}">{page}</div>'
            svg_divs.append(f'<div class="page ms-page">{header_html}<div class="ms-music">{svg}</div></div>')
        else:
            svg_divs.append(f'<div class="page">{svg}</div>')

    # Keep 1 Verovio unit == 0.1 mm so left/right staff barlines (120 units = 12 mm)
    # align flush with the header and author block.
    html = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><style>"
        "@page { size: A4 portrait; margin: 0; }"
        "html, body { margin: 0; padding: 0; background: #fff; "
        "font-family: 'Edwin', 'Georgia', 'Times New Roman', serif; color: #000; }"
        ".page { width: 210mm; height: 297mm; page-break-after: always; overflow: hidden; "
        "box-sizing: border-box; display: flex; flex-direction: column; align-items: stretch; }"
        ".page:last-child { page-break-after: auto; }"
        ".ms-page { padding: 11mm 0 6mm 0; }"
        ".ms-header { padding: 0 12mm 1.5mm 12mm; flex: 0 0 auto; }"
        ".ms-title { text-align: center; font-size: 21pt; font-weight: 400; line-height: 1.15; margin: 0; }"
        ".ms-subtitle { text-align: center; font-size: 11.5pt; font-weight: 400; line-height: 1.28; margin-top: 0.8mm; }"
        ".ms-author { text-align: right; font-size: 9.8pt; font-weight: 400; line-height: 1.25; margin-top: 2mm; }"
        ".ms-author-line { margin: 0; }"
        ".ms-pagenum { padding: 0 12mm 1.5mm 12mm; font-size: 10.5pt; font-weight: 700; flex: 0 0 auto; }"
        ".ms-pagenum-left { text-align: left; }"
        ".ms-pagenum-right { text-align: right; }"
        ".ms-music { flex: 1 1 auto; width: 210mm; min-height: 0; overflow: hidden; }"
        ".ms-music svg { width: 210mm; height: 244mm; display: block; }"
        "g.tempo tspan { font-size: 320px !important; }"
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
