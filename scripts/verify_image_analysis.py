"""真实端到端验证：mock 破损件消息（带真实图片附件）→ 下载 → GLM-4.5V 图片分析 → 证据链。

用法：.venv/bin/python scripts/verify_image_analysis.py
"""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from asda_connectors import MockSpApiConnector
from asda_core.config import get_settings
from asda_core.templates import TemplateStore
from asda_executors import Executor
from asda_llm import build_llm_client
from asda_pipeline import Pipeline
from asda_rag import EmbeddingClient, PolicyRetriever
from asda_repo import ActionRepository, CaseRepository, create_engine, create_session_factory


async def main() -> int:
    s = get_settings()
    ports = MockSpApiConnector(base_url=s.mock_base_url)
    llm = build_llm_client(s)
    engine = create_engine(s.database_url)
    sf = create_session_factory(engine)
    pipe = Pipeline(
        ports=ports, llm=llm, settings=s, repo=CaseRepository(sf),
        rag=PolicyRetriever(sf, EmbeddingClient(s), threshold=s.rag_threshold),
        executor=Executor(ports=ports, action_repo=ActionRepository(sf), templates=TemplateStore(s.templates_dir)),
    )
    msgs = json.loads((Path("data/fixtures/messages.json")).read_text(encoding="utf-8"))
    m = next(x for x in msgs if x.get("message_id") == "msg_1001")  # 破损手机壳 + 真实图片
    state = await pipe.run({
        "store_id": "us-main", "channel": "buyer_message",
        "channel_ref": f"imgverify_{m['message_id']}", "received_at": m["sent_at"],
        "text": m["text"], "attachments": m.get("attachments", []),
        "order_hint": m.get("order_hint"),
    })
    analyses = [e.payload for e in state["case"].evidence if e.evidence_type.value == "image_analysis"]
    traces = [e.payload for e in state["case"].evidence if e.evidence_type.value == "llm_call" and e.payload["tool"] == "analyze_image"]
    print("=== 图片分析结果 ===")
    print(json.dumps(analyses, ensure_ascii=False, indent=1))
    if traces:
        t = traces[0]
        print(f"=== trace === ok={t['ok']} ms={t['ms']} error={t.get('error')}")
        if "output" in t:
            print("=== 模型原始返回 ===")
            print(json.dumps(t["output"], ensure_ascii=False, indent=1)[:800])
    print(f"=== 判定 === source={state['verdict'].source} liability={state['verdict'].liability.value} "
          f"action={state['verdict'].suggested_action} status={state['case'].status.value}")
    await engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
