# 多渠道跨境售后纠纷 Agent（客服）

证据驱动的**售后裁决流水线**：多渠道（邮件/站内信/退货工单/A-to-Z 索赔）归一化为 Case →
规则引擎 + LLM + RAG 判定责任（强制证据链）→ 风险闸门分流（自动/人工）→ 动作执行全审计可回滚 →
周报反哺产品供应链。

- 方案设计：[DESIGN.md](./DESIGN.md)
- 技术实现：[IMPLEMENTATION.md](./IMPLEMENTATION.md)（架构/数据模型/状态机/LLM 契约/卡点/准备清单）
- 技术选型：[TECH_STACK.md](./TECH_STACK.md)（第三方库选型说明）

---

## 快速启动（完整运行）

```bash
# 1. 安装依赖（Python 3.11+，自动装全部 10 个包）
make install

# 2. 启动本地基础设施（Postgres/Redis/Mailpit）
make infra

# 3. 配置环境变量
make env            # 生成 .env，编辑填入 ASDA_LLM_API_KEY（可选，无 key 走降级模式）

# 4. 初始化数据库 + 政策知识库
make migrate        # 数据库迁移（幂等）
make ingest-policies  # 政策入库（无 key 降级 hash 向量）

# 5. 启动服务（三个终端，各自保持运行）
make mock           # 终端 A：mock 服务器（模拟 SP-API/物流/索赔）
make api            # 终端 B：人工工作台 API（:8000）

# 6. 跑流水线演示（mock 消息 → 裁决 → 落库）
make demo           # 终端 C：10 条消息处理，结果写入 Postgres

# 7. 打开工作台
浏览器访问 http://localhost:8000/   # 案件列表 / 详情 / 人工复核
```

验证：

```bash
curl localhost:8000/api/v1/cases              # 查看落库的 case 列表
curl localhost:8000/api/v1/cases/{id}/handoff # 交接包（转人工的 case）
curl localhost:8000/api/v1/cases/{id}         # 详情（证据链）
# 人工复核（awaiting_human 的 case）：
curl -X POST localhost:8000/api/v1/cases/{id}/review \
  -H "Content-Type: application/json" \
  -d '{"decision": "confirmed", "reviewer": "ops"}'
# 邮件：浏览器打开 http://localhost:8025（Mailpit）
# 工作台：浏览器打开 http://localhost:8000/（案件列表/详情/人工复核 UI）
```

> ⚠️ 工作台没有案件？先确认 `make demo` 跑过（数据在 Postgres）；重跑演示前 `make reset-cases` 清空旧数据。

使用 **uv**（推荐，若已安装）替代 `make install`：
```bash
uv sync            # 安装 workspace 全部包 + dev 组
```

---

## 常用命令（Makefile）

| 命令 | 作用 |
|---|---|
| `make install` | 创建 venv 并安装全部包 + 开发工具 |
| `make infra` | docker compose 启动 Postgres/Redis/Mailpit |
| `make migrate` | 应用数据库迁移（schema_migrations 记录，幂等） |
| `make mock` | 启动 mock 服务器（:8100） |
| `make api` | 启动人工工作台 API + 工作台 UI（:8000） |
| `make demo` | 流水线端到端演示：mock 消息 → 裁决 → 落库 |
| `make reset-cases` | 清空业务数据（重跑 demo 前用） |
| `make seed-mail` | 注入测试邮件到 Mailpit |
| `make test` | 跑测试（单元 + Postgres 集成，连不上自动 skip） |
| `make smoke` | 端到端冒烟（需 mock 在跑） |
| `make env` | 从模板生成 `.env` |
| `make env-check` | 查看当前生效配置（密钥打码） |
| `make ingest-policies` | 政策入库（RAG） |
| `make policy-validate` | 政策校验（入库前自动执行） |
| `make policy-coverage` | 政策覆盖率统计（实际 vs 期望矩阵） |
| `make policy-check` | 政策变更检查（sources.json，有变更退出码非零） |
| `make fetch-policy` | 抓取政策页 → 待审核草稿（用法见脚本） |
| `make lint` | ruff + mypy |

---

## 目录结构

```
├── DESIGN.md / IMPLEMENTATION.md / TECH_STACK.md   # 设计/实现/选型文档
├── packages/
│   ├── core/          # Case 模型、状态机、枚举、配置、模板（asda_core）
│   ├── rules/         # 物流异常分析 + 判定决策表 R1-R6（asda_rules）
│   ├── risk/          # 风险评分 + 硬闸门 G1-G5（asda_risk）
│   ├── llm/           # LLM 客户端：LangChain（默认）/ OpenAI 直连 + PromptStore（asda_llm）
│   ├── connectors/    # Connector 协议 + Mock 实现（asda_connectors）
│   ├── repo/          # SQLAlchemy 仓储：Case/证据/动作/审计 + 迁移器（asda_repo）
│   ├── executors/     # 动作执行器：幂等键 + actions 落库 + 重试（asda_executors）
│   ├── rag/           # 政策 RAG：embedding/入库/检索/校验/抓取（asda_rag）
│   └── pipeline/      # LangGraph 流水线编排（asda_pipeline）
├── apps/api/          # FastAPI 人工工作台后端 + 工作台 UI（static/）
├── infra/
│   ├── docker-compose.yml          # Postgres(pgvector)/Redis/Mailpit
│   ├── mock/mock_server.py         # 假 SP-API + 物流 + 索赔 + 库存
│   ├── mock/seed_mail.py           # 测试邮件注入
│   └── db/migrations/              # SQL 迁移
├── data/
│   ├── fixtures/       # 合成测试数据（订单/物流/消息/政策/索赔）
│   ├── policies/       # 政策运营：sources.json / coverage_target / 模板 / 草稿
│   ├── prompts/        # LLM system prompt 模板（adjudicate/图片/翻译/抽取）
│   ├── templates/      # 通知邮件模板（refund/replacement/reject/investigate）
│   └── eval/           # 评估集（seed_cases.jsonl）
├── scripts/            # demo/smoke/migrate/env_check/政策工具
└── tests/              # pytest 测试（100 个）
```

---

## 配置（.env）

复制 `.env.example` → `.env`，完整清单见 `.env.example`。核心项：

| 变量 | 说明 |
|---|---|
| `ASDA_LLM_API_KEY` | LLM key（裁决/图片/翻译/抽取/向量化需要；不填走降级模式） |
| `ASDA_LLM_PROVIDER` | `langchain`（默认，统一客户端）或 `openai`（兼容直连） |
| `ASDA_LLM_MODEL` | 主模型，默认 `gpt-4o` |
| `ASDA_LLM_EMBEDDING_MODEL` | RAG 政策向量化模型，默认 `text-embedding-3-small` |
| `ASDA_LLM_BASE_URL` | OpenAI 兼容端点（DeepSeek/Qwen/GLM/Kimi/本地 vLLM 等）；留空 = OpenAI 官方 |
| `ASDA_LLM_VISION_MODEL` | 图片分析专用视觉模型（主模型无视觉时配） |
| `ASDA_DATABASE_URL` | Postgres 连接串（docker compose 默认） |
| `ASDA_MOCK_BASE_URL` | mock 服务器地址，默认 `http://localhost:8100` |
| `ASDA_PROMPTS_DIR` / `ASDA_TEMPLATES_DIR` | prompt / 邮件模板目录 |

风控阈值（退款上限、物流判定、闸门阈值等 26 个变量）也全部可在 `.env` 覆盖，见 `.env.example`；改完用 `make env-check` 确认生效。

---

## 当前状态

**✅ 已实现（104 测试 + ruff + mypy 全绿）**
- 核心域：Case 模型、状态机、枚举、配置（任意 CWD 读 .env）、统一日志（结构化 key=value）
- 规则引擎：物流异常识别、决策表 R1-R6（阈值可配置）
- 风险：加权评分、硬闸门 G1-G5、三档分流（阈值可配置）
- LLM：LangChain 统一客户端（默认）+ OpenAI 直连备选；prompt 外部化（data/prompts）
- 流水线：LangGraph 编排（normalize→evidence→adjudicate→risk→execute/escalate）
- 仓储：Case/证据/动作/审计落库 Postgres，幂等去重 + 终态短路
- 执行器：幂等键 + actions 表 + 指数退避重试（agent/human 统一）
- 人工工作台 API + **UI**：case 列表/筛选/详情/交接包/复核（confirmed/modified/rejected），浏览器访问 http://localhost:8000/
- RAG：政策入库/检索（pgvector，marketplace/生效期过滤）+ 运营工具（模板/校验/覆盖率/变更检查/抓取草稿）
- Mock 环境：假 SP-API/物流/索赔/库存、Mailpit 邮箱、fixtures、评估集

**⏳ 待实现（可选方向）**
1. 周报报表 API（weekly_reports 表已就绪）
2. 评估集回归工具（data/eval/ 已有种子数据）
3. 真实 SP-API connector（需亚马逊开发者账号）
4. **图片分析接入流水线**（多模态破损检测，详见下方「图片分析（待接入）」说明）

### 图片分析（待接入）

**现状**：多模态破损检测的上层能力已就绪，但流水线从未调用——
- ✅ `LLMPorts.analyze_image` 协议、`LLMClient` / `LangChainLLMClient` 两个客户端实现（视觉模型独立配置 `ASDA_LLM_VISION_MODEL`）
- ✅ `ImageAnalysis` 证据模型、证据评分逻辑、`IMAGE_ANALYSIS` 证据枚举
- ❌ `collect_evidence` 不下载附件、不调 `analyze_image`——`bundle.images` 恒为空，证据链无图片分析
- ⚠️ 当前 R5（破损）规则只依赖 `has_image`（附件里有没有图）布尔 + 买家描述，图片内容未参与判定

**接入方案**（约 3 处改动）：
1. `EvidencePorts` 加 `get_attachment(uri) -> bytes | None`：connector 实现下载（mock 从本地 fixtures 图片读，生产从 S3）
2. `collect_evidence`：有 image 附件 → 下载 → `analyze_image` → 填 `bundle.images` + `IMAGE_ANALYSIS` 证据 + `llm_call` trace（图片分析计为辅助调用，UI 自动展示）
3. fixtures 准备真实图片文件（mock attachments 的 uri 指向本地图片）

**预期收益**：破损判定从"买家说破损 + 有图"升级为"规则 R5 + 模型图片分析（破损类型/严重度/置信度）"双重证据，判定依据更扎实。

---

## 无账号开发说明

整套系统除 LLM 外不需要任何真实电商账号即可开发测试：
mock 服务器模拟 SP-API/物流/索赔/库存，Mailpit 模拟邮箱，fixtures 覆盖判定矩阵全分支
（详见 [data/fixtures/README.md](./data/fixtures/README.md)）。
拿到真实账号后，connector 换成真实实现即可，下游零改动。
