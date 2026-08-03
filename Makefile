# 项目常用命令
# 用法：make <target>，例如 make test / make mock

VENV := .venv/bin

.PHONY: install infra mock seed-mail test smoke env lint

## 安装依赖（venv + 全部包 editable 安装 + 开发工具）
install:
	python3 -m venv .venv
	$(VENV)/pip install -e packages/core -e packages/rules -e packages/risk -e packages/connectors -e packages/llm fastapi uvicorn pytest

## 启动本地基础设施（Postgres/Redis/Mailpit）
infra:
	docker compose -f infra/docker-compose.yml up -d

## 启动 mock 服务器（订单/物流/索赔/退款，端口 8100）
mock:
	$(VENV)/python -m uvicorn mock_server:app --app-dir infra/mock --port 8100

## 注入测试邮件到 Mailpit（需先 make infra）
seed-mail:
	$(VENV)/python infra/mock/seed_mail.py

## 跑核心测试（状态机/规则引擎/风险评分）
test:
	$(VENV)/python -m pytest

## 端到端冒烟（需先启动 mock 服务器：make mock）
smoke:
	$(VENV)/python scripts/smoke.py

## 从模板生成 .env（已有则不覆盖）
env:
	cp -n .env.example .env || true

## Lint + 类型检查
lint:
	$(VENV)/python -m ruff check packages tests scripts infra/mock 2>/dev/null || $(VENV)/ruff check packages tests scripts infra/mock
	$(VENV)/python -m mypy packages 2>/dev/null || true
