"""邮件模板存储测试：加载、渲染、缺失 fail-fast、配置默认值。"""

import pytest
from asda_core.config import Settings
from asda_pipeline.templates import REQUIRED_TEMPLATES, TemplateStore

TEMPLATES_DIR = Settings(_env_file=None).templates_dir


def test_loads_all_required_templates():
    store = TemplateStore(TEMPLATES_DIR)
    assert store.validate() == []
    for name in REQUIRED_TEMPLATES:
        assert len(store.get(name)) > 0


def test_render_replacement_with_variables():
    store = TemplateStore(TEMPLATES_DIR)
    body = store.render("replacement", order_number="113-123", tracking_number="REPL1")
    assert "REPL1" in body
    assert "113-123" in body
    assert "{tracking_number}" not in body


def test_missing_template_fails_fast(tmp_path):
    store = TemplateStore(tmp_path)
    with pytest.raises(FileNotFoundError, match="邮件模板不存在"):
        store.get("refund")
    assert store.validate() == list(REQUIRED_TEMPLATES)


def test_settings_defaults_for_new_thresholds():
    """新增配置项默认值：物流阈值 / 闸门阈值 / 模板目录。"""
    s = Settings(_env_file=None)
    assert s.logistics_stalled_days == 7
    assert s.logistics_no_pickup_hours == 48
    assert s.gate_g2_a2z_count == 2
    assert s.gate_g2_refund_rate == 0.30
    assert s.gate_g3_evidence_min == 0.4
    assert s.gate_g4_confidence_min == 0.6
    assert s.buyer_risk_weights == {"a2z": 0.6, "refund": 0.4}
    assert s.templates_dir.name == "templates"


def test_logistics_thresholds_are_configurable():
    """自定义停滞阈值生效（如 3 天算停滞）。"""
    from datetime import UTC, datetime, timedelta

    from asda_rules import TrackingEvent, analyze_shipment

    now = datetime(2025, 6, 10, 12, 0, tzinfo=UTC)
    events = [
        TrackingEvent(event_type="picked_up", occurred_at=now - timedelta(days=5)),
        TrackingEvent(event_type="in_transit", occurred_at=now - timedelta(days=4)),
    ]
    # 默认 7 天：不判定停滞
    assert analyze_shipment(events, now=now).anomalies == []
    # 配置 3 天：判定停滞
    custom = analyze_shipment(events, now=now, stalled_threshold_days=3)
    assert any(a.type == "stalled_7d" for a in custom.anomalies)
