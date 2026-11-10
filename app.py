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


def _patch_pywebview_qt6_download() -> None:
    """pywebview 6.2.1's Qt backend (webview/platforms/qt.py,
    BrowserView.on_download_requested) unconditionally calls
    download.setPath(path) to accept a download — a QWebEngineDownloadItem
    (Qt5/PySide2) method that doesn't exist on QWebEngineDownloadRequest,
    the class PyQt6/PySide6 renamed it to. Every download in this app (Save
    Session, the alignment-report CSV exports, the lasso gene CSVs — see
    ALLOW_DOWNLOADS below) goes through this path, so on Linux (the only
    platform using the Qt backend — see requirements.txt) each one crashes
    right after the native Save-As dialog closes. No pywebview release
    fixes this as of 6.2.1, and it reproduces across the whole PyQt6 6.x
    line, not just recent Qt6 releases (confirmed against 6.4.3 and 6.11.x)
    — it's the Qt5-vs-Qt6 API rename, not a version regression.

    Patched here at startup, rather than editing the installed package
    in-place, so a fresh `pip install -r requirements.txt` into a new venv
    doesn't silently reintroduce the crash. No-ops if the Qt backend isn't
    in use, or if a future pywebview release already carries the fix."""
    try:
        from webview.platforms import qt as _qt_platform
    except ImportError:
        return  # not on the Qt backend (Windows/macOS use WebView2/Cocoa)
    if not getattr(_qt_platform, "_qt6", False):
        return  # PyQt5/PySide2 — setPath() is correct there, nothing to patch

    import inspect
    try:
        if "setDownloadDirectory" in inspect.getsource(_qt_platform.BrowserView.on_download_requested):
            return  # already fixed upstream
    except (OSError, TypeError):
        pass

    def on_download_requested(self, download):
        old_path = download.url().path()
        suffix = _qt_platform.QtCore.QFileInfo(old_path).suffix()
        path, _ = _qt_platform.QFileDialog.getSaveFileName(
            self, self.localization['global.saveFile'], old_path, '*.' + suffix
        )
        if path:
            file_info = _qt_platform.QtCore.QFileInfo(path)
            download.setDownloadDirectory(file_info.absolutePath())
            download.setDownloadFileName(file_info.fileName())
            download.accept()

    _qt_platform.BrowserView.on_download_requested = on_download_requested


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
    _patch_pywebview_qt6_download()
    # Off by default in pywebview — without it, Qt/GTK/Cocoa silently drop
    # any browser-side file download (e.g. the Explore view's "Save Session"
    # button) instead of prompting a native Save As dialog.
    webview.settings["ALLOW_DOWNLOADS"] = True
    window = webview.create_window("Kairns", url, width=1440, height=920, min_size=(1024, 700))
    set_webview_window(window)  # lets the landing page's "Browse…" data-dir picker use this window
    webview.start()


if __name__ == "__main__":
    main()
