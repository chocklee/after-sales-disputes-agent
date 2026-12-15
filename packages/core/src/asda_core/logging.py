"""统一日志：标准库 logging + key=value 业务字段 + 可选 JSON 结构化输出与 request_id 追踪。"""

from __future__ import annotations

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

_FORMAT = "%(asctime)s %(levelname)-7s [%(name)s] %(message)s"
_DATEFMT = "%Y-%m-%dT%H:%M:%S"

request_id_var: ContextVar[str] = ContextVar("asda_request_id", default="-")


class JsonFormatter(logging.Formatter):
    """单行 JSON 结构化日志（含 request_id，便于 ELK/Loki 采集）。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "request_id": request_id_var.get(),
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def _build_formatter(log_format: str | None) -> logging.Formatter:
    if log_format == "json":
        return JsonFormatter()
    return logging.Formatter(_FORMAT, datefmt=_DATEFMT)


def setup_logging(level: str | int = "INFO", *, log_format: str | None = None) -> None:
    """全局日志配置（幂等：已有 handler 不重复添加，仅按需切换 formatter）。"""
    root = logging.getLogger()
    if root.handlers:
        root.setLevel(level)
        if log_format is not None:
            formatter = _build_formatter(log_format)
            for h in root.handlers:
                h.setFormatter(formatter)
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_build_formatter(log_format))
    root.addHandler(handler)
    root.setLevel(level)


def get_logger(name: str) -> logging.Logger:
    """按模块名取 logger（建议前缀 asda.<module>）。"""
    setup_logging()
    return logging.getLogger(name)


def kv(**fields: Any) -> str:
    """构造 key=value 日志片段：kv(case_id=1, band='green') → 'case_id=1 band=green'。"""
    parts = []
    for key, value in fields.items():
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            value = ",".join(str(v) for v in value)
        elif isinstance(value, dict):
            value = ",".join(f"{k}={v}" for k, v in value.items())
        parts.append(f"{key}={value}")
    return " ".join(parts)
