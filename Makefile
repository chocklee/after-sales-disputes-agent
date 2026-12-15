# 项目常用命令
# 用法：make <target>，例如 make test / make mock

VENV := .venv/bin

.PHONY: install infra mock seed-mail test smoke env api demo scheduler weekly-report reset-cases migrate env-check lint \
        fetch-policy policy-validate policy-coverage policy-check ingest-policies

## 安装依赖（venv + 全部包 editable 安装 + 开发工具）
install:
	python3 -m venv .venv
	$(VENV)/pip install \
		-e packages/core -e packages/rules -e packages/risk \
		-e packages/connectors -e packages/llm -e packages/repo \
		-e packages/executors -e packages/rag -e packages/pipeline \
		-e apps/api \
		fastapi uvicorn pytest ruff mypy

## 启动本地基础设施（Postgres/Redis/Mailpit）
infra:
	docker compose -f infra/docker-compose.yml up -d

## 启动 mock 服务器（订单/物流/索赔/退款，端口 8100）
mock:
	$(VENV)/python -m uvicorn mock_server:app --app-dir infra/mock --port 8100

## 注入测试邮件到 Mailpit（需先 make infra）
seed-mail:
	$(VENV)/python infra/mock/seed_mail.py

## 跑测试（单元 + Postgres 集成，连不上自动 skip）
test:
	$(VENV)/python -m pytest

## 端到端冒烟（需先启动 mock 服务器：make mock）
smoke:
	$(VENV)/python scripts/smoke.py

## 从模板生成 .env（已有则不覆盖）
env:
	cp -n .env.example .env || true

## 启动人工工作台 API（:8000，需 make infra + make mock）
api:
	$(VENV)/python -m uvicorn asda_api.main:app --port 8000

## 流水线端到端演示：处理 mock 消息 → 裁决 → 落库（需 make infra + make mock + make migrate）
demo:
	$(VENV)/python scripts/demo.py

## 轮询调度器：常驻拉取邮件/退货工单/A2Z 索赔（--once 单轮跑完退出，cron 友好）
scheduler:
	$(VENV)/python scripts/scheduler.py

## 每周退货原因报表：输出 Markdown + CSV 到 data/reports/
weekly-report:
	$(VENV)/python scripts/weekly_report.py

## 清空业务数据（重跑 demo 前用；政策库/表结构保留）
reset-cases:
	$(VENV)/python scripts/reset_data.py

## 应用数据库迁移（需先 make infra）
migrate:
	$(VENV)/python scripts/migrate.py

## 查看当前生效配置（密钥打码）
env-check:
	$(VENV)/python scripts/env_check.py

## 抓取政策页 → 待审核草稿（用法见脚本）
fetch-policy:
	$(VENV)/python scripts/fetch_policy.py --help

## 政策校验（入库前自动执行；也可单独跑）
policy-validate:
	$(VENV)/python scripts/ingest_policies.py --dry-run

## 政策覆盖率统计（实际 vs 期望矩阵）
policy-coverage:
	$(VENV)/python scripts/policy_coverage.py

## 政策变更检查（sources.json；有变更退出码非零）
policy-check:
	$(VENV)/python scripts/policy_sync.py

## 政策入库（RAG，需先 make infra + make migrate）
ingest-policies:
	$(VENV)/python scripts/ingest_policies.py

## Lint + 类型检查
lint:
	$(VENV)/ruff check packages apps tests scripts infra/mock
	$(VENV)/mypy packages apps --ignore-missing-imports

## 离线黄金集评测
eval:
	$(VENV)/python scripts/eval_runner.py
