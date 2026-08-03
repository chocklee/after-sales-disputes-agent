"""统一日志测试：kv 格式、配置幂等、流水线产生结构化日志。"""

import logging

from asda_core.logging import kv, setup_logging


def test_kv_formats_fields_and_skips_none():
    assert kv(case_id="abc", band="green", skip=None) == "case_id=abc band=green"
    assert kv(gates=["G1", "G2"]) == "gates=G1,G2"
    assert kv(empty=None) == ""


def test_setup_logging_idempotent():
    setup_logging("INFO")
    root = logging.getLogger()
    handlers_before = len(root.handlers)
    setup_logging("DEBUG")  # 重复调用不新增 handler
    assert len(root.handlers) == handlers_before


def test_pipeline_emits_structured_logs(caplog):
    """流水线跑一个 case 产生 case.created / verdict / risk.scored 日志。"""
    import asyncio

    from asda_pipeline import Pipeline

    from tests.fakes import FakeLLM, FakePorts, make_event

    ports = FakePorts()
    pipeline = Pipeline(ports=ports, llm=FakeLLM())
    with caplog.at_level(logging.INFO, logger="asda.pipeline"):
        asyncio.run(
            pipeline.run(
                make_event(
                    text="Hi, I received the phone case yesterday and it arrived broken - crack on the corner. Photo attached.",
                    order_hint="113-1234567-8901234",
                    attachments=[{"type": "image", "uri": "s3://mock/cracked.jpg", "sha256": "h1"}],
                )
            )
        )

    records = caplog.records
    events = {r.getMessage().split(" ", 1)[0] for r in records}
    assert "case.created" in events
    assert "verdict" in events
    assert "risk.scored" in events
    # 日志含 key=value 字段
    verdict_log = next(r.getMessage() for r in records if r.getMessage().startswith("verdict"))
    assert "liability=seller" in verdict_log
    assert "action=replacement" in verdict_log
