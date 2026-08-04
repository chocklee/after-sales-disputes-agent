"""Prompt 模板存储：从外部目录加载 system prompt（不再硬编码在代码里）。

目录结构（默认 data/prompts/，可用 ASDA_PROMPTS_DIR 覆盖）：
    adjudicate.md      裁决器
    image_analysis.md  图片破损分析
    extract_order.md   订单号抽取
    signals.md         意图信号分类（正则未命中时的 LLM 兜底）
    translate.md       翻译（占位符 {target_lang}）

加载后缓存；文件缺失 → fail fast（抛 LLMError），避免静默用旧 prompt。
模板渲染用 {name} 占位符替换（避免 str.format 与 prompt 内花括号冲突）。
"""

from __future__ import annotations

from pathlib import Path

from asda_llm.errors import LLMError  # noqa: F401  # re-export 供调用方使用

REQUIRED_PROMPTS = ("adjudicate", "image_analysis", "extract_order", "signals", "translate")


class PromptStore:
    def __init__(self, directory: Path) -> None:
        self._directory = Path(directory)
        self._cache: dict[str, str] = {}

    @property
    def directory(self) -> Path:
        return self._directory

    def get(self, name: str) -> str:
        """加载 prompt 全文（按文件名 name.md，带缓存）。"""
        if name not in self._cache:
            path = self._directory / f"{name}.md"
            if not path.exists():
                raise LLMError(
                    f"Prompt 文件不存在: {path}（ASDA_PROMPTS_DIR 应包含 "
                    f"{', '.join(REQUIRED_PROMPTS)}.md）"
                )
            self._cache[name] = path.read_text(encoding="utf-8").strip()
        return self._cache[name]

    def render(self, name: str, **variables: str) -> str:
        """渲染带占位符的 prompt（如 translate 的 {target_lang}）。"""
        text = self.get(name)
        for key, value in variables.items():
            text = text.replace("{" + key + "}", value)
        return text

    def validate(self) -> list[str]:
        """检查必备 prompt 是否存在，返回缺失列表（空 = 完整）。"""
        return [name for name in REQUIRED_PROMPTS if not (self._directory / f"{name}.md").exists()]
