"""全局配置（IMPLEMENTATION.md §12）：环境变量前缀 ASDA_，可被 .env 覆盖。

优先级：显式传参 > 环境变量 > .env 文件 > 默认值。
.env 用项目根绝对路径（不依赖当前工作目录——从 IDE/脚本/cron 任意 CWD 运行都能读到）。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_RISK_WEIGHTS = {
    "amount": 0.30,
    "buyer": 0.25,
    "evidence": 0.20,
    "policy": 0.15,
    "sentiment": 0.10,
}

# 项目根目录（packages/core/src/asda_core/config.py → 上溯 4 级）
PROJECT_ROOT = Path(__file__).resolve().parents[4]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ASDA_",
        env_file=PROJECT_ROOT / ".env",
        extra="ignore",
    )

    # --- 环境与日志可观测 ---
    app_env: Literal["development", "staging", "production"] = "development"
    log_level: str = "INFO"  # DEBUG | INFO | WARNING | ERROR
    log_format: Literal["text", "json"] = "text"

    # --- LLM（真实 API，用户提供 key） ---
    llm_provider: str = "langchain"  # langchain（默认，统一客户端）| openai（兼容直连）| 其他
    llm_api_key: str = ""
    llm_model: str = "gpt-4o"  # 主模型（裁决/翻译/抽取）
    llm_base_url: str | None = None  # OpenAI 兼容端点：DeepSeek/Qwen/GLM/Kimi/OpenRouter/本地 vLLM 等
    llm_fallback_model: str = ""  # 主模型超时/故障时的自动降级备用模型
    llm_fallback_base_url: str | None = None
    llm_fallback_api_key: str = ""
    llm_vision_model: str | None = None  # 图片分析专用视觉模型（如主模型无视觉，如 DeepSeek）；空则用主模型
    llm_embedding_model: str = "text-embedding-3-small"  # RAG 政策向量化模型（OpenAI 兼容 embeddings）
    llm_timeout_s: float = 30.0
    llm_max_retries: int = 2
    llm_pii_redaction: bool = True
    prompt_guard_mode: Literal["off", "audit", "block"] = "audit"
    daily_token_budget: int = 0  # 0 = 不限制；>0 启用租户日 Token 预算熔断
    langfuse_enabled: bool = False
    otel_enabled: bool = False
    rag_threshold: float = 0.72  # RAG 相似度阈值（按 embedding 模型调整：OpenAI 0.72；bge-m3 等本地模型通常 0.5-0.6）
    llm_embedding_base_url: str | None = None  # embedding 独立端点（如 DeepSeek 无 embedding，需配硅基流动/智谱/OpenAI）；留空 = 用 llm_base_url
    prompts_dir: Path = Path("data/prompts")  # system prompt 模板目录（adjudicate/image_analysis/extract_order/translate.md）
    templates_dir: Path = Path("data/templates")  # 通知邮件模板目录（refund/replacement/reject/investigate.md）

    # --- Mock 环境 ---
    mock_base_url: str = "http://localhost:8100"
    mock_email_imap: str = "localhost"
    mock_email_port: int = 1143

    # --- 轮询调度器（需求 1：持续拉取邮件/退货工单/平台索赔） ---
    scheduler_poll_interval_s: int = 300  # 站内信/退货/邮件轮询间隔
    scheduler_claims_interval_s: int = 60  # A2Z 索赔轮询间隔（72h 响应时限 → 最高频，见 a2z_response_hours）
    scheduler_once: bool = False  # True = 单轮跑完退出（cron 友好）；False = 常驻循环

    # --- 邮件接入 ---
    # 开发：mailpit（只有 SMTP + HTTP API，无 IMAP——GitHub issue #52 一直未实现）；
    # 生产：imap（真实邮箱，ImapEmailConnector）。
    email_connector_type: str = "mailpit"  # mailpit | imap
    mailpit_base_url: str = "http://localhost:8025"
    email_imap_host: str = "localhost"
    email_imap_port: int = 993  # 993 = SSL；143 = 明文/STARTTLS
    email_imap_ssl: bool = True
    email_imap_user: str = ""
    email_imap_password: str = ""
    email_imap_folder: str = "INBOX"

    # --- 数据库 & 连接池调优 ---
    database_url: str = "postgresql+asyncpg://asda:asda_dev@localhost:5432/asda"  # docker compose 默认
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_timeout_s: int = 30
    db_pool_recycle_s: int = 1800

    # --- 异步任务队列（Scheduler Producer / Worker 解耦） ---
    queue_backend: Literal["inline", "memory", "redis"] = "inline"
    redis_url: str = ""
    redis_stream_key: str = "asda:events"
    redis_consumer_group: str = "asda-workers"

    # --- 生产外部连接器（Amazon SP-API / 承运商物流 / S3 附件存储） ---
    sp_api_endpoint: str = "https://sellingpartnerapi-na.amazon.com"
    sp_api_lwa_client_id: str = ""
    sp_api_lwa_client_secret: str = ""
    sp_api_lwa_refresh_token: str = ""
    sp_api_marketplace_id: str = "ATVPDKIKX0DER"
    carrier_api_base_url: str = ""
    carrier_api_key: str = ""
    s3_bucket: str = ""
    s3_endpoint_url: str = ""
    s3_region: str = "us-east-1"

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

    # --- 物流判定阈值（规则引擎，可配置） ---
    logistics_stalled_days: int = 7  # 转运停滞多少天算异常（stalled_7d）
    logistics_no_pickup_hours: int = 48  # 揽收超多少小时无扫描（no_pickup_48h）

    # --- 风险闸门阈值（硬闸门 G2-G4 与买家评分权重） ---
    gate_g2_a2z_count: int = 2  # 买家近 90 天 A2Z 次数 >= 此值 → 恶意嫌疑
    gate_g2_refund_rate: float = 0.30  # 买家 90 天退款率 > 此值 → 恶意嫌疑
    gate_g2_cases_7d: int = 2  # 买家近 7 天售后/索赔次数 >= 此值 → 恶意嫌疑
    gate_g3_evidence_min: float = 0.4  # 证据充分度 < 此值 → G3 证据不足
    gate_g4_confidence_min: float = 0.6  # 裁决置信度 < 此值或无引用 → G4 政策模糊
    buyer_risk_weights: dict[str, float] = {"a2z": 0.6, "refund": 0.4}  # 买家评分内部分量权重

    # --- 灰度放量与熔断（Shadow → Copilot → Canary → Full） ---
    execution_mode: Literal["shadow", "copilot", "canary", "full"] = "full"
    canary_max_amount: float = 30.0
    canary_channels: list[str] = Field(default_factory=lambda: ["buyer_message", "return_request"])
    misjudgment_circuit_breaker_rate: float = 0.01  # 最近人工覆盖率 > 1% 自动降级为 copilot
    misjudgment_min_samples: int = 20
    auto_reply_unmatched_email: bool = True  # 生产建议 false（或 shadow/copilot 模式自动抑制直发）

    # --- 工作台鉴权、限流、CORS 与双人审批 ---
    auth_enabled: bool = False
    auth_tokens: dict[str, dict[str, str]] = Field(default_factory=dict)
    auth_users: dict[str, dict[str, str]] = Field(default_factory=dict)
    auth_jwt_secret: str = ""
    auth_jwt_issuer: str = ""
    auth_jwt_audience: str = ""
    rate_limit_rpm: int = 0  # 0 = 不限制；>0 启用每分钟每用户/IP 滑动窗口限流
    cors_origins: list[str] = Field(default_factory=list)
    dual_approval_enabled: bool = False
    dual_approval_threshold: float = 100.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
