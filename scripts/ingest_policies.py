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
from asda_rag import EmbeddingClient, ingest_policies, load_policies_file
from asda_repo import create_engine, create_session_factory

DEFAULT_FILE = Path("data/fixtures/policies.json")


async def main(file: str) -> int:
    settings = Settings(_env_file=None)
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    try:
        policies = load_policies_file(file)
        embedder = EmbeddingClient(get_settings())
        mode = "真实 embedding" if embedder._client is not None else "hash 向量（未配置 key）"
        inserted = await ingest_policies(session_factory, policies, embedder)
        print(f"政策文件 {file}: {len(policies)} 条，新增入库 {inserted} 条（{mode}）")
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", default=str(DEFAULT_FILE))
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.file)))
