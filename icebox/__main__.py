"""TEC-11 主程序启动入口: python3 -m icebox."""

from __future__ import annotations

import logging
import signal
import sys

import uvicorn

from .config import ConfigManager
from .server.app import create_app


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    cfg_mgr = ConfigManager()
    srv = cfg_mgr.snapshot().get("server", {})
    host = str(srv.get("host", "0.0.0.0"))
    port = int(srv.get("port", 8000))

    app = create_app(cfg_mgr.path)

    def _handle_sig(signum, _frame):
        logging.info("Received signal %s, shutting down safely...", signum)
        app.state.engine.emergency_shutdown()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
