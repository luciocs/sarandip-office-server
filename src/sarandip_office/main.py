# SPDX-License-Identifier: AGPL-3.0-only
"""Entry point: `sarandip-office` (reads SARANDIP_* from the environment)."""

from __future__ import annotations

import logging

import uvicorn

from sarandip_office.app import create_app
from sarandip_office.settings import Settings


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings.from_env()
    app = create_app(settings)
    # The server speaks plain HTTP. Put TLS in front of it (the device firmware requires https://).
    # --forwarded-allow-ips is left at its safe default; set it only when your proxy is on another host.
    uvicorn.run(app, host=settings.host, port=settings.port, proxy_headers=True, log_level="info")


if __name__ == "__main__":
    main()
