#!/usr/bin/env python3
"""Kairns — MEA x Spatial browser (standalone).

Launches a local Flask server serving the wizard SPA and opens it in a
native app window (via pywebview) rather than the system browser — so it
reads as a real desktop app, not a browser tab. Runs identically whether
started with `python app.py` from source or as the packaged executable
built by kairns.spec (PyInstaller bundles this file as the entry point;
see kairns/routes.py's _pkg_dir() for how bundled static/template files
are located in both cases).

Experiment data is never bundled — point KAIRNS_DATA_ROOT at wherever it
lives on disk (defaults to a "data" folder next to kairns/routes.py).

Set KAIRNS_NO_BROWSER=1 to run headless instead (serve over plain HTTP,
no window) — for running on a remote/headless machine, or local debugging
with a real browser's devtools.
"""

import os
import socket
import threading
import time

from flask import Flask

from kairns.routes import kairns, _KAIRNS_SRC, set_webview_window


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_server(port: int, timeout: float = 10.0) -> None:
    """Block until the Flask thread is actually accepting connections, so
    the webview window doesn't try to load the URL before the server's up
    (a fixed sleep would either race on a slow machine or waste time on a
    fast one)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)


def create_app() -> Flask:
    # static_folder=None: the blueprint serves its own /static/browser.js and
    # /static/browser.css routes directly, so Flask's automatic static
    # handler is disabled to avoid the two registrations colliding.
    app = Flask(
        __name__,
        static_folder=None,
        template_folder=str(_KAIRNS_SRC / "templates"),
    )
    app.register_blueprint(kairns)
    return app


def main() -> None:
    port = int(os.environ.get("KAIRNS_PORT", "0")) or _free_port()
    url = f"http://127.0.0.1:{port}/"
    app = create_app()

    if os.environ.get("KAIRNS_NO_BROWSER"):
        print(f"Kairns running at {url} (Ctrl+C to stop)")
        app.run(host="127.0.0.1", port=port, debug=False, threaded=True, use_reloader=False)
        return

    # Flask runs in a background thread; pywebview's event loop must own the
    # main thread (required on macOS, and webview.start() blocks until the
    # window closes anyway). The thread is a daemon so it's torn down
    # automatically once the window closes and main() returns — no explicit
    # server shutdown needed.
    threading.Thread(
        target=lambda: app.run(host="127.0.0.1", port=port, debug=False, threaded=True, use_reloader=False),
        daemon=True,
    ).start()
    _wait_for_server(port)

    import webview
    # Off by default in pywebview — without it, Qt/GTK/Cocoa silently drop
    # any browser-side file download (e.g. the Explore view's "Save Session"
    # button) instead of prompting a native Save As dialog.
    webview.settings["ALLOW_DOWNLOADS"] = True
    window = webview.create_window("Kairns", url, width=1440, height=920, min_size=(1024, 700))
    set_webview_window(window)  # lets the landing page's "Browse…" data-dir picker use this window
    webview.start()


if __name__ == "__main__":
    main()
