"""执行器测试：幂等键、actions 落库、重试、故障注入（内存仓库，无 DB）。"""

from __future__ import annotations

import asyncio

from asda_core.config import Settings
from asda_core.enums import Channel
from asda_core.models import Case
from asda_core.templates import TemplateStore
from asda_executors import Executor, MemoryActionRepository, idempotency_key

from tests.fakes import FakePorts


def make_case() -> Case:
    return Case(store_id="us-main", channel=Channel.BUYER_MESSAGE, channel_ref="msg_exec", order_number="113-1234567-8901234")


def run(coro):
    return asyncio.run(coro)


def test_success_records_action():
    ports = FakePorts()
    executor = Executor(ports=ports, action_repo=MemoryActionRepository())
    case = make_case()

    result = run(executor.execute(case, "refund", params={"order_number": "113-1234567-8901234", "amount": 25.99}))

    assert result.status == "success"
    assert result.payload == {"refund_id": "rf_113-1234567-8901234", "amount": 25.99, "order_number": "113-1234567-8901234"}
    assert ("refund", {"order_id": "113-1234567-8901234", "amount": 25.99}) in ports.calls
    # 落库：success + attempt_count
    record = run(executor.repo.get_by_key(result.record["idempotency_key"]))
    assert record["status"] == "success"
    assert record["attempt_count"] == 1
    assert record["actor"] == "agent"


def test_idempotent_duplicate_no_second_call():
    ports = FakePorts()
    executor = Executor(ports=ports, action_repo=MemoryActionRepository())
    case = make_case()
    params = {"order_number": "113-1234567-8901234", "amount": 25.99}

    first = run(executor.execute(case, "refund", params=params))
    second = run(executor.execute(case, "refund", params=params))  # 相同幂等键

    assert first.status == "success"
    assert second.status == "success"
    assert second.duplicate is True
    assert second.action_id == first.action_id
    # 渠道只被调用一次
    assert len([c for c in ports.calls if c[0] == "refund"]) == 1


def test_idempotency_key_differs_by_params():
    key1 = idempotency_key(make_case().id, "refund", {"amount": 10.0})
    key2 = idempotency_key(make_case().id, "refund", {"amount": 20.0})
    assert key1 != key2


def test_retry_then_success():
    """前 1 次失败，重试后成功 → attempt_count=2。"""
    ports = FakePorts(fail_refund_times=1)
    executor = Executor(ports=ports, action_repo=MemoryActionRepository(), retry_base_seconds=0.01)
    case = make_case()

    result = run(executor.execute(case, "refund", params={"order_number": "113-1234567-8901234", "amount": 25.99}))

    assert result.status == "success"
    assert result.attempt_count == 2
    record = run(executor.repo.get_by_key(result.record["idempotency_key"]))
    assert record["attempt_count"] == 2
    assert record["status"] == "success"


def test_failed_after_max_attempts():
    """持续失败 → 重试耗尽 → failed + error，记录 attempt_count=max。"""
    ports = FakePorts(fail_refund_times=999)
    executor = Executor(ports=ports, action_repo=MemoryActionRepository(), max_attempts=3, retry_base_seconds=0.01)
    case = make_case()

    result = run(executor.execute(case, "refund", params={"order_number": "113-1234567-8901234", "amount": 25.99}))

    assert result.status == "failed"
    assert result.attempt_count == 3
    assert "simulated refund failure" in (result.error or "")
    record = run(executor.repo.get_by_key(result.record["idempotency_key"]))
    assert record["status"] == "failed"
    assert record["attempt_count"] == 3


def test_replacement_no_stock_fails():
    ports = FakePorts(out_of_stock_skus={"SKU-A1"})
    executor = Executor(ports=ports, action_repo=MemoryActionRepository(), retry_base_seconds=0.01)
    case = make_case()

    result = run(executor.execute(case, "replacement", params={"order_number": "113-1234567-8901234", "sku": "SKU-A1"}))

    assert result.status == "failed"
    assert "Insufficient stock" in (result.error or "")


def test_notification_sent_on_success():
    """成功动作附带模板通知（FakePorts 记录 send_message）。"""
    ports = FakePorts()
    templates = TemplateStore(Settings(_env_file=None).templates_dir)
    executor = Executor(ports=ports, action_repo=MemoryActionRepository(), templates=templates)
    case = make_case()

    run(executor.execute(case, "refund", params={"order_number": "113-1234567-8901234", "amount": 25.99}))

    assert any(c[0] == "send_message" for c in ports.calls)
