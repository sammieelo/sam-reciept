"""Starts the Sammie Tech and Mobile Hub receipt system. Settings come from environment variables or the .env file."""
import logging
import os
import sys
import threading
import time
import webbrowser

import uvicorn

from desk import config, local
from desk.web import create_app


def open_browser():
    for _ in range(60):
        if local.running() == "this":
            webbrowser.open(f"http://localhost:{config.PORT}")
            return
        time.sleep(0.5)


if __name__ == "__main__":
    already = local.running()
    if already == "other":
        sys.exit(local.OTHER)
    if already == "this":
        print("\n  The receipt system is already running in another window. You can close this one.\n")
        if os.environ.get("OPEN_BROWSER"):
            webbrowser.open(f"http://localhost:{config.PORT}")
        sys.exit()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = create_app()
    if os.environ.get("OPEN_BROWSER") and not (config.DATA_DIR / "setup.key").exists():
        threading.Thread(target=open_browser, daemon=True).start()
    # One process only: live alerts and sign-in limits are held in memory.
    uvicorn.run(app, host=config.HOST, port=config.PORT, workers=1, log_level="warning",
                proxy_headers=False, server_header=False, limit_concurrency=300, timeout_keep_alive=15, timeout_graceful_shutdown=3)
