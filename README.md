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
make mock           # 终端 A：mock 服务器（模拟 SP-API/物流/索赔，:8100）
make api            # 终端 B：人工工作台 API（:8000）

# 或启动带 JWT 登录 / RBAC / 高额双人审批的完整联调工作台（推荐）：
.venv/bin/python scripts/run_live_workbench.py

# 若本地未开启 Docker，也可零依赖启动内存演示版（自带 6 条典型工单 + 演示账号）：
.venv/bin/python scripts/run_demo_workbench.py

# 6. 跑流水线演示（mock 消息 → 裁决 → 落库）
make demo           # 终端 C：10 条消息处理，结果写入 Postgres

# 7. 启动轮询调度器（持续拉取邮件/退货工单/A2Z 索赔，可选）
make scheduler      # 常驻循环；单轮跑完（cron 友好）用：make scheduler -- --once

# 8. 打开工作台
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

> ⚠️ 工作台没有案件？先确认 `make demo` 跑过（数据在 Postgres）；重跑演示前 `make reset-cases` 清空旧数据。使用 `run_live_workbench.py` 或 `run_demo_workbench.py` 时，工作台会启用 JWT 登录与多角色权限控制，可直接点击登录弹窗卡片体验：
>
> | 账号 | 密码 | 角色 (`role`) | 店铺范围 (`store_id`) | 说明 |
> |---|---|---|---|---|
> | `admin` | `admin123` | `admin` | `*`（全店铺） | 全店铺工单查看、复核/A2Z 提交与双人终审 |
> | `us_supervisor` | `super123` | `supervisor` | `us-main` | `us-main` 店铺工单 + 高额退款（`≥ $100`）双主管二审终批 |
> | `us_agent` | `agent123` | `agent` | `us-main` | `us-main` 店铺数据隔离，高额单提交后进入主管二审队列 |
> | `viewer` | `viewer123` | `viewer` | `*`（全店铺） | 只读审计视角，禁止人工复核与 A2Z 提交 |

每周退货原因报表（数据来自 cases/actions 表）：

```bash
make weekly-report   # 输出 Markdown + CSV 到 data/reports/（可挂 cron 每周一跑）
```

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
| `make scheduler` | 轮询调度器：常驻拉取邮件/退货工单/A2Z 索赔（`--once` 单轮，cron 友好） |
| `make weekly-report` | 每周退货原因报表：Markdown + CSV 输出到 data/reports/ |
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
| `make eval` | 离线黄金评估集回归（`scripts/eval_runner.py`） |
| `make lint` | ruff + mypy |

---

## 目录结构

```
├── DESIGN.md / IMPLEMENTATION.md / TECH_STACK.md   # 设计/实现/选型文档
├── packages/
│   ├── core/          # Case 模型、状态机、枚举、配置、模板（asda_core）
│   ├── rules/         # 物流异常分析 + 判定决策表 R1-R7（asda_rules）
│   ├── risk/          # 风险评分 + 硬闸门 G1-G5（asda_risk）
│   ├── llm/           # LLM 客户端：LangChain（默认）/ OpenAI 直连 + PromptStore（asda_llm）
│   ├── connectors/    # Connector 协议 + Mock/IMAP/Mailpit 实现 + 轮询调度器（asda_connectors）
│   ├── repo/          # SQLAlchemy 仓储：Case/证据/动作/审计/游标 + 周报聚合 + 迁移器（asda_repo）
│   ├── executors/     # 动作执行器：幂等键 + actions 落库 + 重试（asda_executors）
│   ├── rag/           # 政策 RAG：embedding/入库/检索/校验/抓取（asda_rag）
│   └── pipeline/      # LangGraph 流水线编排（asda_pipeline）
├── apps/api/          # FastAPI 人工工作台后端（含 JWT/RBAC、周报与附件代理）+ 前端（static/）
├── infra/
│   ├── docker-compose.yml          # Postgres(pgvector)/Redis/Mailpit
│   ├── mock/mock_server.py         # 假 SP-API + 物流 + 索赔 + 库存
│   ├── mock/seed_mail.py           # 测试邮件注入
│   └── db/migrations/              # SQL 迁移（含 poll_cursors、weekly_report_snapshots）
├── deploy/
│   ├── k8s/                        # Kubernetes deployment / ingress / hpa 清单
│   └── monitoring/                 # Prometheus alerts + Grafana dashboard 模板
├── data/
│   ├── fixtures/       # 合成测试数据（订单/物流/消息/政策/索赔/图片）
│   ├── policies/       # 政策运营：sources.json / coverage_target / 模板 / 草稿
│   ├── prompts/        # LLM system prompt 模板（裁决/图片/翻译/抽取/意图信号）
│   ├── templates/      # 通知邮件模板（refund/replacement/reject/investigate）
│   ├── reports/        # 每周报表产物（weekly-*.md/csv，gitignore）
│   └── eval/           # 评估集（seed_cases.jsonl）
├── scripts/            # demo/live/worker/scheduler/weekly_report/eval_runner/export_bad_cases/backup_db 等
└── tests/              # pytest 测试（177 个：147 离线单测 + 30 Postgres 集成）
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
| `ASDA_SCHEDULER_POLL_INTERVAL_S` / `ASDA_SCHEDULER_CLAIMS_INTERVAL_S` | 轮询间隔：站内信/退货/邮件 300s；A2Z 索赔 60s（72h 时限最高频） |
| `ASDA_SCHEDULER_ONCE` | `true` = 调度器单轮跑完退出（cron 友好） |
| `ASDA_EMAIL_CONNECTOR_TYPE` | 邮件接入：`mailpit`（开发，HTTP API）/ `imap`（生产，真实邮箱） |
| `ASDA_MAILPIT_BASE_URL` | mailpit API 地址，默认 `http://localhost:8025` |
| `ASDA_EMAIL_IMAP_HOST` / `PORT` / `USER` / `PASSWORD` / `FOLDER` | 生产 IMAP 邮箱配置（`imap` 类型时） |
| `ASDA_AUTH_ENABLED` / `ASDA_AUTH_USERS` / `ASDA_AUTH_JWT_SECRET` | 工作台鉴权开关、用户凭据映射与 HS256 JWT 签名配置 |
| `ASDA_DUAL_APPROVAL_ENABLED` / `ASDA_DUAL_APPROVAL_THRESHOLD` | 高额退款双主管二次复核开关与触发阈值（默认 `$100`） |
| `ASDA_EXECUTION_MODE` / `ASDA_CANARY_MAX_AMOUNT` | 四阶段灰度放量模式（`shadow`/`copilot`/`canary`/`full`）与误判熔断参数 |
| `ASDA_QUEUE_BACKEND` / `ASDA_REDIS_URL` | 异步任务队列后端（`inline` / `memory` / `redis` Streams） |
| `ASDA_PROMPT_GUARD_MODE` / `ASDA_RATE_LIMIT_RPM` / `ASDA_DAILY_TOKEN_BUDGET` / `ASDA_LLM_PII_REDACTION` | 企业安全护栏：Prompt 注入检测（`off`/`audit`/`block`）、RPM 限流、日 Token 预算与 PII 脱敏 |
| `ASDA_DB_POOL_SIZE` / `ASDA_DB_MAX_OVERFLOW` | Postgres 连接池大小与溢出配置 |

风控阈值（退款上限、物流判定、闸门阈值等 26 个变量）也全部可在 `.env` 覆盖，见 `.env.example`；改完用 `make env-check` 确认生效。

---

## 当前状态

**✅ 已实现（177 测试 + ruff / mypy 58 源文件全绿）**
- 核心域：Case 模型、状态机、枚举、配置（任意 CWD 读 .env + 连接池参数可配）、统一日志（结构化 + `request_id` 关联）
- 规则引擎：物流异常识别（揽收超时/停滞/派送失败/退回寄件人/延迟报破损）、决策表 R1-R7（阈值可配置）——R7 退回寄件人按原因细分（地址错误/拒收→买家责任拒绝，破损/无法投递→卖家责任退款）
- **意图信号**：六信号（reports_lost/reports_damage/wants_return/address_error/refused/threatens_review）正则快路径 + LLM 语义分类兜底（sha256 缓存、失败降级纯正则）
- 实体抽取：订单号正则 + LLM 兜底（多平台格式，排除快递单号），抽取失败→邮件自动回复/转人工（禁止猜测）
- **买家画像与风险闸门**：支持接入买家历史端口（`BUYER_PROFILE` 入证据链，含 7 天售后频次 / 90 天 A2Z / 退款率 / 差评风险标记），加权评分与硬闸门 G1-G5 三档分流（LLM 裁决输入保持纯净隔离）
- LLM：LangChain 统一客户端（默认，支持备用模型降级链）+ OpenAI 直连备选；prompt 外部化（data/prompts，缺失 fail-fast）
- 流水线：LangGraph 编排（normalize→evidence→adjudicate→risk→execute/escalate），LLM 调用全程 trace 进证据链（可审计回放）
- **四阶段灰度放量与误判熔断**：支持 `shadow` / `copilot` / `canary` / `full` 四模式及最近人工覆盖率超阈值自动降级熔断
- 仓储与队列解耦：Case/证据/动作/审计/轮询游标/周报快照落库 Postgres，幂等去重 + 终态短路；支持 `MemoryTaskQueue` / `RedisStreamsTaskQueue` + `EventWorker`（`scripts/worker.py`）生产消费者解耦
- 执行器：支持全额退款 / **部分退款（`partial_refund`）** / 补发 / 拒绝 / 调查 / **A-to-Z 申诉提交**，idempotency_key 幂等透传 + 指数退避重试 + 高额退款双主管二次复核
- **轮询调度器 & 生产适配器**：多通道独立间隔 + 游标持久化断点续拉；提供 `AmazonSpApiConnector`、`CarrierTrackingConnector`、`S3AttachmentStore` 生产适配器与 Mailpit / ImapEmailConnector 邮件接入
- **每周报表 & API**：支持 Markdown + CSV 输出（`scripts/weekly_report.py`）及 `GET /api/v1/reports/weekly`（JSON/CSV）、`GET /api/v1/reports/weekly/history` 历史快照落库查询
- **人工工作台 API + 重构前端 UI**：集成三栏工作台、KPI 筛选、分栏证据链 Tabs、运营周报抽屉、A2Z 抗辩函草稿/提交、**HS256 JWT 登录 + 四角色 RBAC + 多店铺隔离 + 举证图片带鉴权代理预览**（`GET /api/v1/cases/{id}/attachment`）
- **企业安全底座、可观测性 & 评测回流**：`/healthz`、`/readyz`、`/metrics`（Prometheus）、Prompt 注入护栏、PII 脱敏、RPM 限流、日 Token 预算、审计日志、多阶段 Dockerfile、`deploy/` K8s/监控模板、`scripts/eval_runner.py` 黄金评估回归与 `scripts/export_bad_cases.py` Bad Case 回流导出
- Mock 环境：假 SP-API/物流/索赔/库存、Mailpit 邮箱、fixtures（含 4 张真实商品图）、评估集

**⏳ 后续规划（可选演进方向）**
1. **真实商业账号生产直连调试**：使用正式亚马逊 SP-API LWA 凭据、17TRACK/AfterShip Key 与 S3 桶进行线下联调压测
2. **工作台对话助手**：客服在工作台直接提问（"这个 case 为什么判买家责任？"、"帮我起草回复"），LLM 以隔离的 tool calling 方式查 case/证据/政策并回答
3. **裁决时 LLM 主动追问证据**：裁决循环中 LLM 可按调用预算主动请求补充证据（如按需拉签收照片或二次视觉核验）
4. **OCR 文字提取**：PDF/发票/截图附件文字提取入证据链
5. **历史判例库进 RAG & CV 低置信度硬拦截强化**：将 `human_reviews` 确认判例向量化入库供相似检索，并在工作台补充手动标记恶意买家黑名单入口

**有意不做的（架构判断，非遗漏）**：规则热更新（规则在代码里可版本化 + 评估集回归，比热更安全）、判例微调模型（数据量不足以微调，RAG 检索判例即可）、视频举证（跨境售后场景占比极低）、重型 Kafka/微服务拆分（`asyncio` 调度器 + `RedisStreamsTaskQueue` 足以平滑扩展）、MySQL/Milvus 替换 Postgres+pgvector（一体部署更简单）、硬性 10s SLA（含多模态 LLM 不现实，改为耗时统计）。

### 图片分析（✅ 已接入流水线）

- ✅ `EvidencePorts.get_attachment(uri)`：mock 从 `data/fixtures/images/` 读（s3://mock-bucket 前缀 + 防路径穿越），生产实现从对象存储读
- ✅ `collect_evidence`：image 附件 → 下载 → 多模态分析 → `bundle.images` + `IMAGE_ANALYSIS` 证据 + `llm_call` trace（图片分析计为辅助调用，UI 证据链自动展示）
- ✅ 失败降级：附件下载失败 / 视觉模型异常 → trace 记 `download_failed`/`failed` + 详情，不阻塞流水线（判定仍基于买家描述 + has_image）
- ✅ 兼容性：`guess_image_mime` 按魔数推断（png/jpg/webp/gif/bmp，data URI 不再写死 jpeg）；视觉模型不支持 structured output 时自动降级纯文本 + JSON 解析（含 GLM `<|begin_of_box|>` 包裹剥离）
- ✅ fixtures：4 张真实商品照片（LoremFlickr，按关键词匹配：破损手机壳/耳机/键盘/台灯），替换了纯色占位图
- ⚠️ R5（破损）规则仍以 `has_image` + 买家描述为主判定，图片分析作为**双重证据**进入证据链与人工复核（LLM 裁决路径的 image_analyses 输入已就绪）；后续可将图片分析置信度纳入 R5 判定权重（如高置信度破损图 → 卖家责任加强）

---

## 无账号开发说明

整套系统除 LLM 外不需要任何真实电商账号即可开发测试：
mock 服务器模拟 SP-API/物流/索赔/库存，Mailpit 模拟邮箱，fixtures 覆盖判定矩阵全分支
（详见 [data/fixtures/README.md](./data/fixtures/README.md)）。
拿到真实账号后，connector 换成真实实现即可，下游零改动。
