"""政策入库：data/fixtures/policies.json → Postgres（pgvector 向量化）。

用法：.venv/bin/python scripts/ingest_policies.py [--file data/fixtures/policies.json]
前置：make infra + make migrate；无 LLM key 时用 hash 向量降级（开发/测试）。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from asda_core.config import Settings, get_settings
from asda_rag import EmbeddingClient, format_report, ingest_policies, load_policies_file, validate_policies
from asda_repo import create_engine, create_session_factory

DEFAULT_FILE = Path("data/fixtures/policies.json")


async def main(file: str) -> int:
    settings = Settings(_env_file=None)
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    try:
        policies = load_policies_file(file)
        report = validate_policies(policies)
        print(format_report(report))
        if not report.is_valid:
            print("❌ 校验未通过，拒绝入库（修复后重试）")
            return 1
        if args.dry_run:
            print("（dry-run：校验通过，未入库）")
            return 0
        embedder = EmbeddingClient(get_settings())
        mode = "真实 embedding（LangChain）" if embedder._embeddings is not None else "hash 向量（未配置 key）"
        inserted = await ingest_policies(session_factory, policies, embedder)
        print(f"政策文件 {file}: {len(policies)} 条，新增入库 {inserted} 条（{mode}）")
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", default=str(DEFAULT_FILE))
    parser.add_argument("--dry-run", action="store_true", help="只校验不入库")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.file)))
