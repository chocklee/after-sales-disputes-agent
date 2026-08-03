"""手动抓取政策页 → 生成待审核草稿 JSON（不自动入库）。

用法：
    .venv/bin/python scripts/fetch_policy.py \
        --url "https://sellercentral.amazon.com/...（官方政策页）" \
        --marketplace amazon_us --doc_type return_policy \
        --policy-id amz-us-return-5.1 --version 4 \
        [--category electronics] [--effective-to 2025-12-31] [--output data/policies/drafts/]

流程：抓取 → 清洗 → 草稿文件（policy_id + content 已填）→ 人工补/改字段
      → make ingest-policies --file <草稿文件> 入库
合规红线：草稿必须人工审核后入库；抓取失败请人工从卖家后台复制。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date
from pathlib import Path

from asda_rag.fetch import fetch_policy_page


async def main(args: argparse.Namespace) -> int:
    print(f"抓取: {args.url} ...")
    try:
        content = await fetch_policy_page(args.url)
    except Exception as e:  # noqa: BLE001
        print(f"❌ 抓取失败: {type(e).__name__}: {e}")
        print("提示：页面可能受反爬保护，请人工从卖家后台帮助中心复制正文后手动整理。")
        return 1
    if len(content) < 50:
        print("❌ 提取正文过短（可能页面结构变化），请人工整理。")
        return 1

    draft = {
        "policy_id": args.policy_id,
        "marketplace": args.marketplace,
        "doc_type": args.doc_type,
        "category": args.category,
        "version": args.version,
        "content": content,
        "effective_from": args.effective_from or date.today().isoformat(),
        "effective_to": args.effective_to,
        "source_url": args.url,
    }
    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{args.policy_id}.json"
    out.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"✅ 草稿已生成（待人工审核）: {out}")
    print(f"   正文 {len(content)} 字 | 审核后入库: make ingest-policies --file {out}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="抓取政策页生成待审核草稿")
    parser.add_argument("--url", required=True, help="官方政策页 URL")
    parser.add_argument("--marketplace", required=True, help="amazon_us / amazon_de / ...")
    parser.add_argument("--doc-type", dest="doc_type", required=True, help="return_policy / a2z_policy / category_rule")
    parser.add_argument("--policy-id", dest="policy_id", required=True, help="唯一业务键（如 amz-us-return-5.1）")
    parser.add_argument("--version", type=int, default=1)
    parser.add_argument("--category", default=None)
    parser.add_argument("--effective-from", dest="effective_from", default=None)
    parser.add_argument("--effective-to", dest="effective_to", default=None)
    parser.add_argument("--output", default="data/policies/drafts")
    sys.exit(asyncio.run(main(parser.parse_args())))
