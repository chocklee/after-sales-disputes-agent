"""配置加载测试：.env 读取（任意 CWD 可读）、优先级、环境变量覆盖。"""

from pathlib import Path

from asda_core import config as cfg
from asda_core.config import Settings


def test_env_file_is_absolute_project_root():
    """.env 用项目根绝对路径——从任意目录运行都能读到，不依赖 CWD。"""
    env_path = Path(cfg.Settings.model_config["env_file"])
    assert env_path.is_absolute()
    assert env_path.name == ".env"
    assert (env_path.parent / "pyproject.toml").exists()  # 确实是项目根


def test_env_file_values_loaded(tmp_path, monkeypatch):
    """模拟从任意 CWD 运行：显式 env_file 仍能读到值。"""
    env = tmp_path / "custom.env"
    env.write_text(
        "ASDA_AUTO_REFUND_LIMIT=88\nASDA_LOGISTICS_STALLED_DAYS=3\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)  # CWD 与 env 文件不同目录
    s = Settings(_env_file=env)
    assert s.auto_refund_limit == 88.0
    assert s.logistics_stalled_days == 3


def test_priority_env_var_over_env_file(tmp_path, monkeypatch):
    """优先级：环境变量 > .env 文件。"""
    env = tmp_path / "custom.env"
    env.write_text("ASDA_AUTO_REFUND_LIMIT=88\n", encoding="utf-8")
    monkeypatch.setenv("ASDA_AUTO_REFUND_LIMIT", "42")
    s = Settings(_env_file=env)
    assert s.auto_refund_limit == 42.0


def test_priority_init_arg_over_env_var(tmp_path, monkeypatch):
    """优先级：显式传参 > 环境变量。"""
    monkeypatch.setenv("ASDA_AUTO_REFUND_LIMIT", "42")
    s = Settings(_env_file=None, auto_refund_limit=77)
    assert s.auto_refund_limit == 77.0


def test_defaults_when_no_env(tmp_path):
    s = Settings(_env_file=tmp_path / "missing.env")
    assert s.llm_provider == "langchain"
    assert s.auto_refund_limit == 100.0
