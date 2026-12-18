# 第三方库技术选型说明

> 配套：IMPLEMENTATION.md §5 技术选型表（架构视角）
> 本文档：每个库的选型理由、候选对比、适用边界与已知风险（工程视角）
> 版本 = 当前声明下限（pyproject.toml）

---

## 0. 选型原则

1. **场景优先**：本系统是"异步 IO 密集 + AI 调用 + 强校验 + 可审计"的裁决流水线，不是高并发 Web 或数据管道——选型围绕这三点
2. **少而精**：能用标准库/已有依赖解决的，不引新库（LangGraph 已带来 langchain-core，LLM 抽象复用同一生态）
3. **可替换边界清晰**：所有外部依赖都藏在接口后（Connector/LLMPorts/Repository），替换成本可控
4. **审计优先**：判定链路可复现、可测试 > 性能微优化（异步框架、类型检查、测试基建为此服务）

---

## 1. 核心运行库

### 1.1 FastAPI 0.141（API 层 + mock 服务器）

| 项 | 说明 |
|---|---|
| 用途 | 人工工作台后端 API、mock 服务器（SP-API 模拟）、未来 webhook 端点 |
| 选型理由 | ① **async 原生**——流水线全链路 async，无同步阻塞适配 ② **pydantic 深度集成**——领域模型即请求/响应 schema，零转换 ③ 自动 OpenAPI 文档（工作台对接方自取）④ Starlette 生态成熟（ASGI 中间件/限流） |
| 候选对比 | Flask（同步 + 无 schema，需自己接 async）；Django+DRF（重，ORM 强绑定，本系统 ORM 独立）；Sanic/Falcon（生态小） |
| 风险 | 大版本 API 演进（0.100+ 已稳定）；依赖 Starlette/pydantic 版本联动 |

### 1.2 SQLAlchemy 2.0 async（数据访问）

| 项 | 说明 |
|---|---|
| 用途 | Case/证据/动作/审计落库、周报聚合查询 |
| 选型理由 | ① 2.0 的 `AsyncSession` 成熟稳定（1.4 开始打磨）② 显式 `Mapped[]` 类型标注，mypy 可全量检查 ③ 完整查询能力（报表聚合、分页、JSONB 操作）④ Alembic 生态（后续正式化迁移） |
| 候选对比 | Tortoise-ORM（轻但生态小、复杂查询弱）；SQLModel（FastAPI 作者作品，但 1.0 前 API 不稳，**评估过、弃用**）；raw asyncpg（无模型映射，查询逻辑散落，可审计性差） |
| 已知坑 | 依赖 greenlet（async 驱动必需）；asyncpg 不支持多语句单次执行（迁移器已做语句拆分）；连接绑定事件循环（测试须共享 loop，已处理） |

### 1.3 asyncpg 0.31（Postgres 驱动）

| 项 | 说明 |
|---|---|
| 选型理由 | 性能最好的 PG async 驱动；JSONB/pgvector 原生支持好；SQLAlchemy 官方推荐组合 |
| 候选对比 | psycopg3 async（同样成熟，SQLAlchemy 也支持；asyncpg 在基准与 pgvector 生态上更优） |
| 风险 | 协议级限制多（如 prepared statement 多语句），由迁移器/ORM 层消化 |

### 1.4 pydantic 2.13（领域模型 + 校验，本系统核心中的核心）

| 项 | 说明 |
|---|---|
| 用途 | ① 领域模型（Case/Verdict/EvidenceBundle）② **LLM 输出强校验**（裁决 JSON Schema）③ 配置加载 ④ LangChain 结构化输出 schema 来源——**一套模型四层用** |
| 选型理由 | 声明式校验 + 序列化 + schema 生成一体；v2 性能（Rust 核心）；`StrEnum`/`Literal`/`Field` 约束直接映射 LLM 输出契约 |
| 候选对比 | attrs/dataclasses（无校验无 schema）；marshmallow（校验与模型分离，schema 生成弱） |
| 风险 | 版本升级偶发行为变化（测试回归覆盖） |

### 1.5 LangGraph 1.2（流水线编排）

| 项 | 说明 |
|---|---|
| 用途 | 裁决流水线状态机图（normalize→evidence→adjudicate→risk→execute/escalate） |
| 选型理由 | ① 图式编排 + **人机中断（interrupt）**——人工复核恢复执行是天然需求 ② checkpoint 持久化（后续接 DB 断点续跑）③ 与 langchain-core 同生态（LLM 客户端互通） |
| 候选对比 | 手写编排（业务状态机我们有——`core.state_machine` 是**业务状态**，LangGraph 是**流程编排**，两者互补不重叠）；Temporal（分布式工作流，重，需服务端，单店场景过度）；Prefect/Dagster（数据管道向） |
| 已知坑 | 1.x API 演进快（`CompiledStateGraph` 导入位置变更踩过）；节点函数需 async 风格一致 |

### 1.6 langchain-openai 1.4 + openai 2.52（LLM 客户端，双实现）

| 项 | 说明 |
|---|---|
| 用途 | 裁决/图片分析/翻译/抽取的模型调用 |
| 选型理由 | **LangChain 统一客户端（默认）**：`with_structured_output(Verdict)` 直接绑定 pydantic，多供应商差异内部处理，原生可扩 Anthropic/Gemini；**openai 直连（备选）**：轻量、无抽象层，兼容端不支持 function calling 时兜底 |
| 候选对比 | LiteLLM（统一网关，**评估过、弃用**——功能重叠但增加一层依赖，且我们已随 langgraph 持有 langchain-core）；各厂商 SDK 手写（多套代码难维护） |
| 风险 | langchain 集成包版本矩阵；`with_structured_output` 依赖模型 function calling 支持（主流模型均支持） |

### 1.7 httpx 0.28（HTTP 客户端）

| 项 | 说明 |
|---|---|
| 用途 | Connector 层（SP-API/mock/物流）所有出站调用 |
| 选型理由 | async 原生、连接池、超时/重试语义清晰、`raise_for_status` 与测试替身形态一致 |
| 候选对比 | requests（同步，需线程池适配）；aiohttp（可用，API 较陈旧） |

---

## 2. 开发与质量工具

| 库 | 版本 | 理由 | 对比 |
|---|---|---|---|
| pytest | 9.1 | fixture 体系（共享事件循环/DB 清理）、`pytest.skip`（集成测试无 DB 自动跳过）、插件生态 | unittest（样板多）；nose（已废弃） |
| ruff | 0.16 | 单二进制覆盖 lint+format+import 排序，毫秒级；规则集与社区同步 | flake8+isort+black 三件套（慢、配置割裂） |
| mypy | 2.3 | 全仓静态类型（58 源文件零错误）；pydantic 插件支持 | pyright（VSCode 生态好，但命令行集成与 CI 不如 mypy 直接） |

---

## 3. 基础设施

| 组件 | 版本 | 选型理由 | 对比/风险 |
|---|---|---|---|
| Postgres 16 + pgvector | docker 镜像 pgvector/pgvector:pg16 | **事务数据与 RAG 向量检索一体**——Case 与政策条款同库，无跨系统一致性问题；pgvector HNSW 满足 top-5 检索量级 | 独立向量库（Milvus/Qdrant）：多一套运维、数据同步链路，单店场景过度 |
| Redis 7 | docker redis:7-alpine | `RedisStreamsTaskQueue` 异步队列解耦 + 分布式限流/状态 | RabbitMQ / Kafka（重）；内存队列（多实例不共享） |
| Mailpit | docker axllent/mailpit | 本地邮箱 mock：SMTP 进 → HTTP API 拉取（Mailpit 无 IMAP），Web UI 看渲染；生产由 `ImapEmailConnector` 对接真实 IMAP | Mailhog（维护停滞）；GreenMail（Java） |

---

## 4. 被评估后否决的候选（及原因）

| 候选 | 否决原因 |
|---|---|
| **LiteLLM**（LLM 统一网关） | 与 langchain 功能重叠，增加抽象层；本系统调用点固定（4 个），不需要动态路由/预算网关 |
| **SQLModel**（ORM） | 未达 1.0，API 不稳；SQLAlchemy 2.0 显式类型更利于 mypy 全量检查 |
| **Temporal**（工作流） | 分布式工作流引擎对单店客服系统过重（需服务端、运维成本）；LangGraph 已覆盖人机中断需求 |
| **Celery / arq**（任务队列） | Celery 与 asyncio 割裂；已采用轻量抽象 `MemoryTaskQueue` / `RedisStreamsTaskQueue` + `EventWorker`，无需引入额外队列框架维护成本 |
| **Alembic**（迁移） | 当前迁移器（SQL 文件 + schema_migrations）够用且零依赖；表结构大改时再正式引入 |
| **Flask / Django** | 见 1.1：async 原生 + pydantic 集成是本系统的硬需求 |

---

## 5. 依赖拓扑（10 个 Workspace 包）

```
asda-core        → pydantic, pydantic-settings（含配置、状态机、JWT/RBAC/安全护栏、指标、评估回流）
asda-rules       → asda-core
asda-risk        → asda-core
asda-llm         → asda-core, openai, langchain-openai(+langchain-core)
asda-connectors  → asda-core, httpx（含 Mock/SP-API/物流/S3/Mailpit/IMAP 与 Memory/Redis 队列）
asda-rag         → asda-core, sqlalchemy, pgvector
asda-repo        → asda-core, sqlalchemy, asyncpg
asda-executors   → asda-core, asda-connectors, asda-repo
asda-pipeline    → asda-core, asda-rules, asda-risk, asda-llm, asda-connectors, asda-rag, langgraph
asda-api         → FastAPI, Uvicorn + 上述业务包 + 静态工作台 UI
dev              → pytest, ruff, mypy
infra / deploy   → postgres+pgvector, redis, mailpit, Dockerfile, deploy/k8s, deploy/monitoring
```

依赖方向单向清晰：core ← 各业务包，无循环；LLM/Repo/Connector 均为可替换实现（接口隔离）。

---

## 6. 版本管理策略

- 所有第三方依赖声明 `>=当前验证版本`（跟随最新，新环境装到最新版）
- 每次升级跑全量回归（177 测试 + ruff + mypy）作为门禁
- 大版本升级（如 pydantic 3 / langgraph 2）走独立分支验证 + 评估集回归
