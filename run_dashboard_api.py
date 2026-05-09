from __future__ import annotations

import os

import uvicorn

from src.dashboard_api import DEFAULT_API_HOST, DEFAULT_API_PORT


def main() -> None:
    host = os.getenv("BTC_DASHBOARD_HOST", DEFAULT_API_HOST)
    port = int(os.getenv("BTC_DASHBOARD_PORT", str(DEFAULT_API_PORT)))
    uvicorn.run("src.dashboard_api:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()