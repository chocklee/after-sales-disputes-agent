"""查看当前生效配置（密钥打码）。用法：make env-check

用途：确认 .env / 环境变量的值是否真正生效——改了配置先跑这个看结果。
"""

from __future__ import annotations

import sys

from asda_core.config import Settings


def _mask(secret: str) -> str:
    if not secret:
        return "（未设置）"
    return f"***{secret[-4:]}"


def main() -> int:
    s = Settings()
    rows = [
        ("LLM provider", s.llm_provider),
        ("LLM 模型", s.llm_model),
        ("LLM base_url", s.llm_base_url or "（OpenAI 官方）"),
        ("LLM 视觉模型", s.llm_vision_model or "（用主模型）"),
        ("LLM embedding 模型", s.llm_embedding_model),
        ("LLM embedding 端点", s.llm_embedding_base_url or f"（用主端点 {s.llm_base_url or 'OpenAI 官方'}）"),
        ("LLM API key", _mask(s.llm_api_key)),
        ("prompts 目录", str(s.prompts_dir)),
        ("templates 目录", str(s.templates_dir)),
        ("数据库", s.database_url),
        ("mock 服务器", s.mock_base_url),
        ("自动退款上限", f"${s.auto_refund_limit:g}"),
        ("日退款限额", f"${s.daily_refund_limit:g}"),
        ("破损报告窗口", f"{s.damage_report_grace_days} 天"),
        ("A2Z 响应时限", f"{s.a2z_response_hours} h"),
        ("物流停滞阈值", f"{s.logistics_stalled_days} 天"),
        ("无揽收阈值", f"{s.logistics_no_pickup_hours} h"),
        ("G2 恶意(A2Z≥/退款率>)", f"{s.gate_g2_a2z_count} 次 / {s.gate_g2_refund_rate:.0%}"),
        ("G3 证据阈值", f"{s.gate_g3_evidence_min:g}"),
        ("G4 置信阈值", f"{s.gate_g4_confidence_min:g}"),
        ("人工复核 SKU", ", ".join(s.manual_review_sku_list) or "（无）"),
    ]
    width = max(len(label) for label, _ in rows)
    print("当前生效配置：")
    print("-" * (width + 40))
    for label, value in rows:
        print(f"{label:<{width}}  {value}")
    print("-" * (width + 40))
    print(f".env 文件: {s.model_config.get('env_file')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
