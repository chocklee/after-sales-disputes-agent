"""PromptStore 测试：外部模板加载、缓存、渲染、缺失 fail-fast。"""

import pytest
from asda_core.config import Settings
from asda_llm import LLMError
from asda_llm.prompts import REQUIRED_PROMPTS, PromptStore

PROMPTS_DIR = Settings(_env_file=None).prompts_dir


def test_loads_all_required_prompts():
    store = PromptStore(PROMPTS_DIR)
    assert store.validate() == []  # 必备 prompt 全在
    for name in REQUIRED_PROMPTS:
        assert len(store.get(name)) > 0


def test_adjudicate_prompt_content():
    store = PromptStore(PROMPTS_DIR)
    content = store.get("adjudicate")
    assert "policy_id" in content
    assert "needs_human" in content


def test_missing_prompt_fails_fast(tmp_path):
    store = PromptStore(tmp_path)
    with pytest.raises(LLMError, match="Prompt 文件不存在"):
        store.get("adjudicate")
    assert store.validate() == list(REQUIRED_PROMPTS)


def test_render_translate_template():
    store = PromptStore(PROMPTS_DIR)
    rendered = store.render("translate", target_lang="de")
    assert "de" in rendered
    assert "{target_lang}" not in rendered


def test_get_is_cached():
    store = PromptStore(PROMPTS_DIR)
    first = store.get("translate")
    # 修改文件内容不影响已加载缓存（进程内一致性）
    (PROMPTS_DIR / "translate.md").write_text("changed", encoding="utf-8")
    try:
        assert store.get("translate") == first
    finally:
        (PROMPTS_DIR / "translate.md").write_text(
            "你是电商客服翻译。把买家消息翻译成{target_lang}，只输出译文本身，不要解释。",
            encoding="utf-8",
        )
