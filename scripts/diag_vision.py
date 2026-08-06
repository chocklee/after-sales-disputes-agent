"""诊断 GLM-4.5V 图片分析调用：打印结构化输出异常 + 降级路径原始返回全文。

用法：.venv/bin/python scripts/diag_vision.py
"""

import asyncio
import base64
import traceback

from asda_connectors import MockSpApiConnector
from asda_core.config import get_settings
from asda_llm import build_llm_client
from langchain_core.messages import HumanMessage, SystemMessage


async def main() -> int:
    s = get_settings()
    ports = MockSpApiConnector(base_url=s.mock_base_url)
    img = await ports.get_attachment("s3://mock-bucket/images/cracked_case_01.jpg")
    print(f"图片字节数: {len(img) if img else None}")
    if not img:
        return 1
    llm = build_llm_client(s)
    print(f"客户端类型: {type(llm).__name__}")
    print(f"视觉模型: {s.llm_vision_model} | provider: {s.llm_provider}")

    b64 = base64.b64encode(img).decode()
    messages = [
        SystemMessage(content=llm._prompts.get("image_analysis")),
        HumanMessage(content=[
            {"type": "text", "text": "分析这张商品照片是否存在运输破损。"},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]),
    ]

    # 1) 结构化输出路径
    print("\n--- 1) with_structured_output 调用 ---")
    try:
        structured = llm._vision_chat.with_structured_output(llm._ImageAnalysisOut)
        result = await structured.ainvoke(messages)
        print("成功:", result)
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"异常: {type(e).__name__}: {str(e)[:300]}")

    # 2) 降级纯文本路径
    print("\n--- 2) 降级纯文本调用 ---")
    try:
        raw = await llm._vision_chat.ainvoke(messages)
        content = str(raw.content)
        print(f"返回内容（repr 前 500）: {repr(content[:500])}")
        print(f"返回内容长度: {len(content)}")
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
