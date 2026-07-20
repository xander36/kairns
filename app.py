#!/usr/bin/env python3
"""Kairns — MEA x Spatial browser (standalone).

Launches a local Flask server serving the wizard SPA and opens it in the
default web browser. Runs identically whether started with `python app.py`
from source or as the packaged executable built by kairns.spec (PyInstaller
bundles this file as the entry point; see kairns/routes.py's _pkg_dir() for
how bundled static/template files are located in both cases).

Experiment data is never bundled — point KAIRNS_DATA_ROOT at wherever it
lives on disk (defaults to a "data" folder next to kairns/routes.py).
"""

import os
import socket
import sys
import threading
import webbrowser

from flask import Flask

from kairns.routes import kairns, _KAIRNS_SRC


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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

    if not os.environ.get("KAIRNS_NO_BROWSER"):
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    print(f"Kairns running at {url} (Ctrl+C to stop)")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True, use_reloader=False)


if __name__ == "__main__":
    main()
