"""通用模板存储（无依赖）：system prompt / 通知邮件模板加载。

目录结构（如 data/templates/）：
    每个模板一个 .md 文件，支持 {占位符} 渲染（避免 str.format 与内容花括号冲突）。
加载后缓存；文件缺失 → fail fast；validate() 列出缺失清单。
"""

from __future__ import annotations

from pathlib import Path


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
                raise FileNotFoundError(f"模板文件不存在: {path}（目录应包含 {name}.md）")
            self._cache[name] = path.read_text(encoding="utf-8").strip()
        return self._cache[name]

    def render(self, name: str, **variables: str) -> str:
        text = self.get(name)
        for key, value in variables.items():
            text = text.replace("{" + key + "}", value)
        return text

    def validate(self) -> list[str]:
        return [name for name in self._required() if not (self._directory / f"{name}.md").exists()]

    def _required(self) -> tuple[str, ...]:
        return ()
