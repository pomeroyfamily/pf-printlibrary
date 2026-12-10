"""python -m app  ->  Print Library on http://localhost:8770 (PL_PORT / PL_HOST to change)."""
import logging
import os

import uvicorn

from .config import load_config
from .web import create_app

if __name__ == "__main__":
    logging.basicConfig(level=os.environ.get("PL_LOG", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, log_level="warning", timeout_graceful_shutdown=2)
