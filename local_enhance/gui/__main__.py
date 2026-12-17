"""Launch the GUI:  python -m gui [--port 8765] [--host 127.0.0.1] [--no-browser]"""
from __future__ import annotations

import argparse
import threading
import webbrowser


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m gui", description="Conductivity Workbench GUI")
    ap.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1", "::1", "localhost"))
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    import uvicorn

    from .server import app

    address = "[::1]" if args.host == "::1" else args.host
    url = f"http://{address}:{args.port}/"
    print(f"Conductivity Workbench GUI -> {url}")
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", proxy_headers=False)


if __name__ == "__main__":
    main()
