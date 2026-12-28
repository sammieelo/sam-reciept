"""Starts the Sammie Tech and Mobile Hub receipt system. Settings come from environment variables or the .env file."""
import logging

import uvicorn

from desk import config
from desk.web import create_app

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # One process only: live alerts and sign-in limits are held in memory.
    uvicorn.run(create_app(), host=config.HOST, port=config.PORT, workers=1, log_level="warning",
                proxy_headers=False, server_header=False, timeout_graceful_shutdown=3)
