"""定期政策变更检查：抓取 sources.json 中的政策页 → 与库中当前版本比对 → 报告。

用法：
    make policy-check            # 手动跑
    cron/scheduler 每日跑        # 定期：有变更才输出差异（供运营审核/通知）

输出：changed（正文与库中不一致）/ new（policy_id 库中不存在）/ missing（抓取失败）
原则：只报告不自动入库——变更草稿由运营人工审核后 ingest。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from asda_core.config import Settings
from asda_rag.fetch import content_digest, fetch_policy_page
from asda_repo import create_engine, create_session_factory
from asda_repo.orm import PolicyDocumentORM
from sqlalchemy import select

SOURCES_FILE = Path("data/policies/sources.json")


async def check_sources(session_factory, sources: list[dict]) -> dict:
    """返回 {changed: [...], new: [...], failed: [...]}。"""
    result = {"changed": [], "new": [], "failed": []}
    async with session_factory() as session:
        for src in sources:
            policy_id = src["policy_id"]
            row = (
                await session.execute(select(PolicyDocumentORM).where(PolicyDocumentORM.policy_id == policy_id))
            ).scalar_one_or_none()
            try:
                content = await fetch_policy_page(src["url"])
            except Exception as e:  # noqa: BLE001
                result["failed"].append({"policy_id": policy_id, "url": src["url"], "error": f"{type(e).__name__}: {e}"})
                continue
            digest = content_digest(content)
            if row is None:
                result["new"].append({"policy_id": policy_id, "url": src["url"], "content_len": len(content)})
            elif content_digest(row.content) != digest:
                result["changed"].append(
                    {
                        "policy_id": policy_id,
                        "url": src["url"],
                        "version": row.version,
                        "old_len": len(row.content),
                        "new_len": len(content),
                    }
                )
    return result


async def main(file: str) -> int:
    data = json.loads(Path(file).read_text(encoding="utf-8"))
    sources = data.get("sources", data)  # 兼容 {sources: [...]} 结构
    settings = Settings(_env_file=None)
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    try:
        result = await check_sources(session_factory, sources)
    finally:
        await engine.dispose()

    print(f"政策源检查完成（{len(sources)} 个页面）")
    print(f"  变更: {len(result['changed'])}  新增: {len(result['new'])}  抓取失败: {len(result['failed'])}")
    for item in result["changed"]:
        print(f"  🔄 {item['policy_id']} v{item['version']}: 正文变化 ({item['old_len']}→{item['new_len']} 字)")
    for item in result["new"]:
        print(f"  🆕 {item['policy_id']}: 库中不存在（先 fetch_policy 建草稿再审核入库）")
    for item in result["failed"]:
        print(f"  ❌ {item['policy_id']}: {item['error']}（人工处理）")
    if result["changed"] or result["new"]:
        print("\n⚠️ 有变更：请运营人工审核后更新入库（政策不可自动入库）")
        return 1  # 有变更 → 非零退出码便于 cron 通知
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", default=str(SOURCES_FILE))
    sys.exit(asyncio.run(main(parser.parse_args().file)))
