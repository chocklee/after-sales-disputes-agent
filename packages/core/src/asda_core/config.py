"""全局配置（IMPLEMENTATION.md §12）：环境变量前缀 ASDA_，可被 .env 覆盖。"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_RISK_WEIGHTS = {
    "amount": 0.30,
    "buyer": 0.25,
    "evidence": 0.20,
    "policy": 0.15,
    "sentiment": 0.10,
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ASDA_", env_file=".env", extra="ignore")

    # --- LLM（真实 API，用户提供 key） ---
    llm_provider: str = "openai"  # openai | anthropic | 其他（SDK 接入点）
    llm_api_key: str = ""
    llm_model: str = "gpt-4o"  # 多模态模型（图片分析 + 裁决）

    # --- Mock 环境 ---
    mock_base_url: str = "http://localhost:8100"
    mock_email_imap: str = "localhost"
    mock_email_port: int = 1143

    # --- 风控阈值（stores.config 可每店覆盖；此处为全局默认） ---
    auto_refund_limit: float = 100.0
    daily_refund_limit: float = 2000.0
    max_refund_per_case: float = 150.0
    damage_report_grace_days: int = 3
    a2z_response_hours: int = 72
    manual_review_sku_list: list[str] = Field(default_factory=list)  # G5 闸门：高价/易碎/新品 SKU
    risk_weights: dict[str, float] = DEFAULT_RISK_WEIGHTS
    risk_green_threshold: float = 0.35
    risk_yellow_threshold: float = 0.65


@lru_cache
def get_settings() -> Settings:
    return Settings()
