"""政策数据校验测试（validate_policies）。"""

from asda_rag import validate_policies

VALID = {
    "policy_id": "amz-us-return-5.1",
    "marketplace": "amazon_us",
    "doc_type": "return_policy",
    "category": None,
    "version": 1,
    "content": "Items that arrive damaged, defective, or materially different from the listing may be returned for a full refund or replacement within 30 days of delivery.",
    "effective_from": "2025-01-01",
    "effective_to": None,
}


def test_valid_policy_passes():
    report = validate_policies([dict(VALID)])
    assert report.is_valid
    assert report.errors == []


def test_missing_required_field():
    p = dict(VALID)
    del p["content"]
    report = validate_policies([p])
    assert not report.is_valid
    assert any("缺少必填字段 content" in e for e in report.errors)


def test_duplicate_policy_id():
    report = validate_policies([dict(VALID), dict(VALID)])
    assert not report.is_valid
    assert any("重复" in e for e in report.errors)


def test_invalid_doc_type():
    p = dict(VALID, doc_type="unknown_type")
    report = validate_policies([p])
    assert not report.is_valid
    assert any("doc_type 非法" in e for e in report.errors)


def test_invalid_date_range():
    p = dict(VALID, effective_from="2025-12-31", effective_to="2025-01-01")
    report = validate_policies([p])
    assert not report.is_valid
    assert any("effective_to 早于" in e for e in report.errors)


def test_bad_date_format():
    p = dict(VALID, effective_from="2025/01/01")
    report = validate_policies([p])
    assert not report.is_valid
    assert any("日期格式非法" in e for e in report.errors)


def test_version_must_be_positive_int():
    report = validate_policies([dict(VALID, version=0)])
    assert not report.is_valid
    assert any("version" in e for e in report.errors)


def test_short_content_warns_not_blocks():
    report = validate_policies([dict(VALID, content="short")])
    assert report.is_valid  # 不阻断
    assert any("过短" in w for w in report.warnings)


def test_fixtures_policies_pass():
    """现有 mock fixtures 必须通过校验（回归保护）。"""
    import json
    from pathlib import Path

    policies = json.loads(Path("data/fixtures/policies.json").read_text(encoding="utf-8"))
    report = validate_policies(policies)
    assert report.is_valid, report.errors
