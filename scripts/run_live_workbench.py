"""连接真实 Docker 基础设施（PostgreSQL / Redis / Mailpit + Mock SP-API）运行工作台服务（端口 8000）。

用法：
    .venv/bin/python scripts/run_live_workbench.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from asda_api.main import create_default_app  # noqa: E402
from fastapi import FastAPI  # noqa: E402

from scripts.run_demo_workbench import (  # noqa: E402
    _build_demo_account_cards,
    _build_demo_auth_users,
)


def build_live_app() -> FastAPI:
    app = create_default_app()
    app.state.settings = app.state.settings.model_copy(
        update={
            "auth_enabled": True,
            "auth_jwt_secret": "demo-workbench-hs256-secret-2026",
            "auth_jwt_issuer": "asda-workbench",
            "auth_jwt_audience": "asda-api",
            "dual_approval_enabled": True,
            "dual_approval_threshold": 100.0,
        }
    )
    app.state.auth_users = _build_demo_auth_users()
    app.state.demo_accounts = _build_demo_account_cards()
    return app


app = build_live_app()

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
