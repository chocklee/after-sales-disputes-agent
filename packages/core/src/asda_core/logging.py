"""统一日志：标准库 logging + key=value 业务字段。

用法：
    from asda_core.logging import get_logger, kv
    logger = get_logger("asda.pipeline")
    logger.info(f"verdict {kv(case_id=case.id, liability='seller', confidence=0.9)}")

约定：
- 业务关键事件打 INFO（case 创建/判定/风险分流/动作执行/升级）
- key=value 字段方便 grep 与日志采集（case_id 贯穿全链路可追踪）
- 级别由 ASDA_LOG_LEVEL 控制（默认 INFO），DEBUG 用于细节
"""

from __future__ import annotations

import logging
import sys
from typing import Any

_FORMAT = "%(asctime)s %(levelname)-7s [%(name)s] %(message)s"
_DATEFMT = "%Y-%m-%dT%H:%M:%S"


def setup_logging(level: str | int = "INFO") -> None:
    """全局日志配置（幂等：已有 handler 不重复添加）。"""
    root = logging.getLogger()
    if root.handlers:
        root.setLevel(level)
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(_FORMAT, datefmt=_DATEFMT))
    root.addHandler(handler)
    root.setLevel(level)


def get_logger(name: str) -> logging.Logger:
    """按模块名取 logger（建议前缀 asda.<module>）。"""
    setup_logging()
    return logging.getLogger(name)


def kv(**fields: Any) -> str:
    """构造 key=value 日志片段：kv(case_id=1, band='green') → 'case_id=1 band=green'。

    None 值跳过（减少噪音）；list/dict 自动紧凑序列化。
    """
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
