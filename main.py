"""Launch the desktop app as a native WebView with a Python processing backend."""

from pathlib import Path
import logging
import sys

import webview

from modules.web_backend import WebBackend


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s [%(name)s] %(message)s",
)


def main() -> int:
    interface_file = Path(__file__).resolve().parent / "web" / "index.html"
    backend = WebBackend()
    window = webview.create_window(
        "Piano Tutorial to MIDI",
        url=str(interface_file),
        js_api=backend,
        width=1440,
        height=940,
        min_size=(760, 620),
        background_color="#000000",
        text_select=True,
    )
    backend._set_window(window)
    window.events.closed += backend._shutdown
    if sys.platform == "win32":
        webview.start(gui="edgechromium", debug=False)
    else:
        webview.start(debug=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
