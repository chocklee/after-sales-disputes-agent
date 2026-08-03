"""通知邮件模板存储：从外部目录加载（不再硬编码在流水线代码里）。

目录结构（默认 data/templates/，可用 ASDA_TEMPLATES_DIR 覆盖）：
    refund.md        退款通知（占位符 {order_number}）
    replacement.md   补发通知（{order_number} / {tracking_number}）
    reject.md        拒绝模板
    investigate.md   调查/签收证据回复

加载后缓存；文件缺失 → fail fast，避免静默用旧文案。
渲染用 {name} 占位符替换（与 PromptStore 同一模式）。
"""

from __future__ import annotations

from pathlib import Path

REQUIRED_TEMPLATES = ("refund", "replacement", "reject", "investigate")


class TemplateStore:
    def __init__(self, directory: Path) -> None:
        self._directory = Path(directory)
        self._cache: dict[str, str] = {}

    @property
    def directory(self) -> Path:
        return self._directory

    def get(self, name: str) -> str:
        if name not in self._cache:
            path = self._directory / f"{name}.md"
            if not path.exists():
                raise FileNotFoundError(
                    f"邮件模板不存在: {path}（ASDA_TEMPLATES_DIR 应包含 "
                    f"{', '.join(REQUIRED_TEMPLATES)}.md）"
                )
            self._cache[name] = path.read_text(encoding="utf-8").strip()
        return self._cache[name]

    def render(self, name: str, **variables: str) -> str:
        text = self.get(name)
        for key, value in variables.items():
            text = text.replace("{" + key + "}", value)
        return text

    def validate(self) -> list[str]:
        return [name for name in REQUIRED_TEMPLATES if not (self._directory / f"{name}.md").exists()]
