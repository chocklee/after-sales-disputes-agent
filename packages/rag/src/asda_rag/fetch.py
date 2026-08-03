"""政策网页采集：抓取官方政策页 → 清洗正文 → 草稿/比对。

设计原则（合规红线）：
- 抓取结果永远是"草稿"，入库必须人工审核（错误政策 = 错误退款）
- 亚马逊有反爬与 ToS 限制——抓取"尽力而为"，失败时明确提示人工处理
- 正文提取用 heuristics（main/article 标签），页面改版可能导致提取不完整——草稿需人工复核

用法见 scripts/fetch_policy.py（单页草稿）与 scripts/policy_sync.py（多源变更检测）。
"""

from __future__ import annotations

import re

import httpx
from bs4 import BeautifulSoup

# 常规浏览器 UA：降低被简单 bot 拦截的概率（不承诺绕过反爬）
_USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"


def extract_policy_text(html: str) -> str:
    """HTML → 政策正文纯文本（清洗导航/脚本/样式，取 main/article 主体）。"""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "form"]):
        tag.decompose()
    main = soup.find("main") or soup.find("article") or soup.body or soup
    text = main.get_text("\n") if main else ""
    # 合并空行、去掉每行首尾空白
    lines = [ln.strip() for ln in text.splitlines()]
    cleaned = "\n".join(ln for ln in lines if ln)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


async def fetch_policy_page(url: str, timeout: float = 20.0) -> str:
    """抓取政策页并提取正文。失败抛 httpx 异常（调用方提示人工处理）。"""
    async with httpx.AsyncClient(
        follow_redirects=True,
        headers={"User-Agent": _USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
        timeout=timeout,
    ) as client:
        resp = await client.get(url)
        resp.raise_for_status()
    return extract_policy_text(resp.text)


def content_digest(text: str) -> str:
    """正文指纹（空白归一化后的 sha256），用于版本比对。"""
    import hashlib

    normalized = re.sub(r"\s+", " ", text).strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
