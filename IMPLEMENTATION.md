# 多渠道跨境售后纠纷 Agent — 技术实现文档

> 配套文档：[DESIGN.md](./DESIGN.md)（方案设计）
> 本文档面向工程实现：架构、数据模型、模块设计、接口契约、LLM 交互、部署与质量保障。
> 技术栈基调：Python 3.12（FastAPI + LangGraph + asyncio）+ Postgres/pgvector + Redis 队列（arq）+ 云部署。

---

## 1. 文档范围

本文档描述系统的**可落地实现方案**，涵盖：

- 服务拓扑与仓库结构
- 数据库 Schema（DDL）
- Case 状态机
- 各模块内部设计（接入、证据、判定、风险、执行、人工、报表）
- API 契约
- LLM 交互契约（Prompt + JSON Schema）
- 错误处理、重试、降级
- 可观测性、安全合规、配置
- 测试策略、部署、里程碑

设计原则（来自 DESIGN.md，实现必须遵守）：

1. 管道式流程，LLM 只做"理解与裁决"，输出 JSON Schema 强约束
2. 多渠道归一化为统一 Case，Case 是唯一事实源
3. 任何自动动作必须有证据链支撑，判定必须带政策引用
4. 规则引擎优先，LLM 兜底
5. 风险闸门决定自动化边界，硬闸门不可被模型覆盖
6. 所有自动动作幂等、可审计、可回滚

---

## 2. 系统架构与部署拓扑

```
                    ┌───────────────────────────────┐
                    │        Scheduler (cron)        │
                    │  邮件轮询 · 索赔时限扫描 · 周报   │
                    └──────┬───────────────┬─────────┘
                           │ 事件           │ 定时
┌──────────────┐    ┌──────▼───────────────▼──────────┐
│ 外部渠道       │    │          API 服务层 (REST)       │
│ IMAP/Gmail    │───▶│  POST /cases (connector 调用)    │
│ SP-API        │    │  GET/POST /cases/:id/*           │
│ Webhook 端点   │    │  /reviews · /reports            │
└──────────────┘    └──────┬───────────────────────────┘
                           │ 入队
                    ┌──────▼───────────────────────────┐
                    │    Redis Queue (arq)              │
                    │  q:ingest · q:evidence · q:judge   │
                    │  q:execute · q:notify             │
                    └──────┬───────────────────────────┘
                           │ 消费
                    ┌──────▼───────────────────────────┐
                    │        Worker (LangGraph)         │
                    │  normalize → evidence → adjudicate│
                    │  → risk → auto_execute / escalate │
                    └──┬──────────┬──────────┬──────────┘
                       │          │          │
              ┌────────▼───┐ ┌────▼─────┐ ┌──▼───────────┐
              │ Postgres    │ │ 向量检索   │ │ LLM Providers│
              │ + pgvector  │ │ (pgvector)│ │ 多模态/文本   │
              │ Case/证据/   │ │ 政策知识库 │ └──────────────┘
              │ 审计/报表    │ └──────────┘
              └────────────┘
```

**部署形态**：本地开发用 Docker Compose；生产用 K8s（或容器平台）。无状态服务（API/Worker/Scheduler）水平扩展；Postgres/Redis 为有状态依赖托管实例。

**扩展性**：Worker 按队列消费者组横向扩容；新增渠道 = 新增 connector 实现 + 不改下游。

---

## 3. 代码仓库结构

```
after-sales-disputes-agent/
├── DESIGN.md
├── IMPLEMENTATION.md              # 本文档
├── TECH_STACK.md
├── pyproject.toml                 # uv workspace（Python monorepo 管理，10 个包）
├── Dockerfile                     # 多阶段生产容器镜像（非 root 运行）
├── apps/
│   └── api/                       # REST API + 人工工作台后端与静态前端
│       ├── src/asda_api/
│       │   ├── auth.py            # JWT / Static Token 鉴权、4 角色 RBAC 与店铺隔离
│       │   ├── main.py            # FastAPI 应用工厂、CORS、RPM 限流、/healthz /readyz /metrics
│       │   └── routes/            # auth, cases (+review/a2z-defense/attachment), reports
│       └── static/                # 重构后的三栏工作台前端（index.html / style.css / app.js）
├── packages/
│   ├── core/                      # Case 模型、状态机、枚举、配置、安全护栏、指标、评估反馈
│   ├── rules/                     # 物流异常分析 + 确定性决策表 R1-R7
│   ├── risk/                      # 风险评分 + 硬闸门 G1-G5
│   ├── llm/                       # LangChain(默认)/OpenAI 客户端 + 备用模型降级链 + PromptStore
│   ├── connectors/                # Mock/SP-API/物流/S3/Mailpit/IMAP + PollingScheduler + 队列 Worker
│   ├── rag/                       # 政策知识库 chunk/embedding/pgvector 检索与运营校验
│   ├── repo/                      # SQLAlchemy async 仓储（Case/证据/动作/审计/游标/周报快照）
│   ├── executors/                 # 退款/部分退款/补发/发信/A2Z 申诉执行器（幂等键 + 重试）
│   └── pipeline/                  # LangGraph 裁决流水线（含灰度模式与误判熔断）
├── data/
│   ├── fixtures/                  # 合成测试数据 + 4 张真实举证图
│   ├── policies/                  # 政策原文、模板、覆盖率基准与数据源清单
│   ├── prompts/                   # 外部化 Prompt 模板
│   └── eval/                      # 评估集（seed_cases.jsonl）
├── scripts/                       # demo / run_live_workbench / run_demo_workbench / worker / scheduler / weekly_report / eval_runner / export_bad_cases / backup_db.sh
├── infra/
│   ├── docker-compose.yml         # Postgres(pgvector) / Redis / Mailpit
│   ├── mock/                      # Mock SP-API + 邮件注入脚本
│   └── db/migrations/             # SQL 迁移（含 poll_cursors、weekly_report_snapshots）
├── deploy/
│   ├── k8s/                       # Kubernetes deployment / ingress / hpa 生产模板
│   └── monitoring/                # Prometheus alerts + Grafana dashboard 模板
└── tests/                         # pytest 回归套件（177 个用例）
```

---

## 4. 数据模型（DDL）

数据库：Postgres 16 + pgvector。迁移工具：Alembic（团队自选，本文档给纯 SQL）。

### 4.1 店铺与买家

```sql
-- 店铺：每店每站点独立命名空间
CREATE TABLE stores (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  code          TEXT NOT NULL UNIQUE,          -- 'us-main', 'de-1'
  marketplace   VARCHAR(32) NOT NULL,          -- 'amazon_us' | 'amazon_de' | 'shopify' ...
  name          TEXT NOT NULL,
  currency      CHAR(3) NOT NULL,
  locale        VARCHAR(16) NOT NULL,          -- 'en_US' | 'de_DE' | 'ja_JP'
  config        JSONB NOT NULL DEFAULT '{}',   -- 阈值覆盖、凭据引用、通知邮箱
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 买家：风险画像随事件滚动更新
CREATE TABLE customers (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  store_id      UUID NOT NULL REFERENCES stores(id),
  external_id   TEXT NOT NULL,                 -- 平台买家 ID
  email_hash    TEXT,                          -- 脱敏：sha256(email + salt)
  risk_profile  JSONB NOT NULL DEFAULT '{}',   -- {a2z_count_90d, refund_rate_90d, case_count_30d}
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (store_id, external_id)
);
```

### 4.2 订单与物流（证据源快照）

```sql
-- 订单快照：判定用的永远是采集时的快照，防后续变更污染
CREATE TABLE orders (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  store_id      UUID NOT NULL REFERENCES stores(id),
  order_number  TEXT NOT NULL,
  customer_id   UUID REFERENCES customers(id),
  snapshot      JSONB NOT NULL,                -- 地址/状态/商品行（原始）
  amount_total  NUMERIC(12,2) NOT NULL,
  currency      CHAR(3) NOT NULL,
  purchased_at  TIMESTAMPTZ,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (store_id, order_number)
);

CREATE TABLE order_items (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  order_id      UUID NOT NULL REFERENCES orders(id),
  sku           TEXT NOT NULL,
  asin          TEXT,
  title         TEXT,
  quantity      INT NOT NULL,
  unit_price    NUMERIC(12,2) NOT NULL,
  category      TEXT
);

-- 物流轨迹：归一化事件序列
CREATE TABLE shipments (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  order_id        UUID NOT NULL REFERENCES orders(id),
  tracking_number TEXT NOT NULL,
  carrier         TEXT NOT NULL,
  status          VARCHAR(32) NOT NULL,   -- pending|in_transit|delivered|failed|returned
  first_tracked_at TIMESTAMPTZ,
  delivered_at    TIMESTAMPTZ,
  raw             JSONB                   -- 上游原始响应
);

CREATE TABLE tracking_events (
  id            BIGSERIAL PRIMARY KEY,
  shipment_id   UUID NOT NULL REFERENCES shipments(id),
  event_type    VARCHAR(32) NOT NULL,   -- picked_up|in_transit|customs|out_for_delivery|delivered|exception
  occurred_at   TIMESTAMPTZ NOT NULL,
  location      TEXT,
  raw           JSONB
);
CREATE INDEX idx_tracking_shipment_time ON tracking_events (shipment_id, occurred_at);
```

### 4.3 Case 与证据（核心）

```sql
CREATE TYPE case_status AS ENUM (
  'open', 'evidence_collecting', 'adjudicating',
  'auto_executing', 'awaiting_human', 'closed', 'escalated'
);
CREATE TYPE risk_band AS ENUM ('green', 'yellow', 'red');

CREATE TABLE cases (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  case_no       TEXT NOT NULL UNIQUE,          -- 如 'US-20250610-000123'
  store_id      UUID NOT NULL REFERENCES stores(id),
  channel       VARCHAR(32) NOT NULL,          -- email|buyer_message|return_request|a2z_claim
  channel_ref   TEXT NOT NULL,                 -- 邮件UID/索赔号/退货号（幂等去重键：store+channel+ref）
  order_id      UUID REFERENCES orders(id),
  customer_id   UUID REFERENCES customers(id),
  issue_type    VARCHAR(32),                   -- lost|damaged|quality|not_as_described|wrong_item|other
  liability     VARCHAR(16),                   -- buyer|seller|carrier|undetermined
  status        case_status NOT NULL DEFAULT 'open',
  risk_score    NUMERIC(5,3),
  risk_band     risk_band,
  verdict       JSONB,                         -- 裁决器完整输出
  handoff       JSONB,                         -- 交接包（见 §7.4）
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  closed_at     TIMESTAMPTZ,
  UNIQUE (store_id, channel, channel_ref)
);
CREATE INDEX idx_cases_status_band ON cases (status, risk_band);
CREATE INDEX idx_cases_created ON cases (created_at DESC);

-- 证据链：判定只认 evidence 表里的东西
CREATE TABLE evidence (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  case_id       UUID NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  evidence_type VARCHAR(32) NOT NULL, -- logistics_event|image_analysis|policy_citation|message_text|order_snapshot
  payload       JSONB NOT NULL,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_evidence_case ON evidence (case_id);

-- 渠道消息（原文+翻译+附件）
CREATE TABLE messages (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  case_id       UUID NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  direction     VARCHAR(8) NOT NULL,           -- inbound|outbound
  channel       VARCHAR(32) NOT NULL,
  original_text TEXT,
  translated_text TEXT,
  attachments   JSONB,                         -- [{type:'image', uri:'s3://...', sha256}]
  sent_at       TIMESTAMPTZ NOT NULL
);
```

### 4.4 动作与审计

```sql
CREATE TABLE actions (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  case_id       UUID NOT NULL REFERENCES cases(id),
  action_type   VARCHAR(32) NOT NULL,  -- refund|replacement|email|a2z_defense|reject_return
  amount        NUMERIC(12,2),
  currency      CHAR(3),
  payload       JSONB,                -- 邮件渲染结果/补发单/申诉ID
  status        VARCHAR(16) NOT NULL DEFAULT 'pending', -- pending|success|failed|reverted
  actor         VARCHAR(16) NOT NULL, -- agent|human
  attempt_count INT NOT NULL DEFAULT 0,
  idempotency_key TEXT NOT NULL UNIQUE,         -- case_id + action_type + hash(payload 关键字段)
  error         TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  completed_at  TIMESTAMPTZ
);

CREATE TABLE audit_logs (
  id            BIGSERIAL PRIMARY KEY,
  case_id       UUID REFERENCES cases(id),
  actor         VARCHAR(16) NOT NULL,   -- agent|human|system
  action        VARCHAR(64) NOT NULL,   -- case.created|evidence.added|verdict.made|refund.executed|human.reviewed
  detail        JSONB,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 学习闭环：人工对 Agent 建议的反馈
CREATE TABLE human_reviews (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  case_id       UUID NOT NULL REFERENCES cases(id),
  suggested     JSONB NOT NULL,        -- Agent 当时的判定+草稿
  decision      VARCHAR(16) NOT NULL,  -- confirmed|modified|rejected
  modified_payload JSONB,              -- 人工修改后的结果
  reviewer      TEXT,
  reviewed_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

### 4.5 政策知识库（RAG）

```sql
CREATE TABLE policy_documents (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  marketplace   VARCHAR(32) NOT NULL,   -- amazon_us|amazon_de|...
  doc_type      VARCHAR(32) NOT NULL,   -- a2z_policy|return_policy|category_rule|message_policy
  category      VARCHAR(64),            -- 类目规则专用，NULL=通用
  version       INT NOT NULL,
  content       TEXT NOT NULL,
  effective_from DATE NOT NULL,
  effective_to  DATE,
  UNIQUE (marketplace, doc_type, category, version)
);

CREATE TABLE policy_chunks (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  document_id   UUID NOT NULL REFERENCES policy_documents(id),
  chunk_index   INT NOT NULL,
  content       TEXT NOT NULL,
  embedding     vector(1536),           -- OpenAI text-embedding-3-small（可按供应商更换维度）
  UNIQUE (document_id, chunk_index)
);
CREATE INDEX idx_chunks_embedding ON policy_chunks USING hnsw (embedding vector_cosine_ops);

CREATE TABLE weekly_reports (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  store_id      UUID NOT NULL REFERENCES stores(id),
  week_start    DATE NOT NULL,
  report        JSONB NOT NULL,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (store_id, week_start)
);
-- ⚠️ 规划表：当前周报由 scripts/weekly_report.py 直接聚合 cases/actions 输出文件（data/reports/），
--    未落此表；需要历史周报查询/API 时再启用。
```

### 4.6 轮询游标（scheduler 断点续拉）

```sql
CREATE TABLE poll_cursors (
  key        TEXT PRIMARY KEY,          -- 通道标识：messages/returns/claims/email
  value      TEXT NOT NULL,             -- 游标值（ISO 时间戳；IMAP 为 UIDVALIDITY:last_uid）
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

迁移：`infra/db/migrations/0004_add_poll_cursors.sql`（DB 不可用时调度器降级内存游标，重启从头拉）。

---

## 5. Case 状态机

```
                    ┌────────────┐
                    │    open    │  ← 事件入队（connector 创建 case）
                    └─────┬──────┘
                          ▼
              ┌─ evidence_collecting ─┐  实体抽取失败/订单查无
              │ 订单快照·物流·图片·消息 │ ────────────────────────┐
              └─────┬────────────────┘                         │
                    ▼                                          │
              ┌─ adjudicating ─┐  规则层先判，LLM 兜底          │
              │ 判定+证据链+引用  │ ──无政策引用/置信度过低───────┤
              └─────┬──────────┘                               │
                    ▼                                          │
              ┌─ risk scoring ─┐  硬闸门 → red                 │
              │  评分+分流      │                              │
              └──┬────┬────┬───┘                               │
        green   │    │yellow  │ red                            │
                ▼    ▼        ▼                                │
        auto_executing  awaiting_human ◀───────────────────────┘
                │      │（工作台确认/修改/拒绝）
                ▼      ▼
              ┌─ closed ─┐   ← 也可从任何状态因异常进入 escalated
              └──────────┘        escalated 视为人工队列，处理完人工 close
```

状态迁移约束（代码层强制）：

| 从 | 到 | 触发 |
|---|---|---|
| open | evidence_collecting | 入队开始 |
| evidence_collecting | adjudicating / escalated | 证据齐全 / 关键证据缺失 |
| adjudicating | risk scoring / escalated | 判定完成 / 无政策引用 |
| risk scoring | auto_executing / awaiting_human | green / yellow-red |
| auto_executing | closed / awaiting_human | 全部动作成功 / 任一失败且重试耗尽 |
| awaiting_human | closed | 人工 review 提交 |
| 任意 | escalated | 异常、时限超时（A2Z 响应时限） |

---

## 6. 模块详细设计

### 6.1 接入层（connectors）

每个 connector 实现统一接口：

```python
# packages/connectors/base.py
class Connector(Protocol):
    """拉取新事件，返回归一化事件列表；ack 按事件回执标记已处理（幂等游标）"""

    async def poll(self) -> list[NormalizedEvent]: ...

    async def ack(self, event_id: str) -> None: ...
```

| Connector | 实现要点 |
|---|---|
| `email-imap`（✅ 已实现） | ImapEmailConnector：UID 游标增量 + UIDVALIDITY 重建检测 + RFC2047/HTML/附件解析（生产）；MailpitConnector：HTTP API（开发——mailpit 从未实现 IMAP，见 GitHub issue #52）；邮件订单无法定位 → LLM 生成回复自动发送 |
| `amazon-sp` | SP-API：Orders（按更新时间增量拉）、Messaging（站内信）、Returns（退货申请）、Fee/Refund（执行退款）；OAuth2 凭据管理（LWA token 刷新）——⏳ 待真实实现，开发用 MockSpApiConnector（接口同构） |
| `webhook` | 平台/ERP 事件端点：验签 → 幂等（event id）→ 入队（⏳ 规划） |

**入队事件**（归一化）：

```jsonc
{
  "event_id": "evt_...",
  "store_id": "us-main",
  "channel": "buyer_message",
  "channel_ref": "msg_123",
  "received_at": "2025-06-10T09:00:00Z",
  "text": "I received a broken item...",
  "attachments": [{"type": "image", "uri": "s3://...", "sha256": "..."}],
  "order_hint": "113-1234567-8901234"   // 可能为空
}
```

**轮询调度器（✅ 已实现，`PollingScheduler`）**：
- A2Z 索赔 priority=0（72h 响应时限，每轮先轮询先处理 + 剩余 <24h WARNING 告警），其余通道按各自间隔
- 每通道独立游标（poll_cursors 表，见 §4.6）：崩溃恢复断点续拉；事件失败不 ack 下轮重试；单通道故障不拖垮整轮
- 单轮模式（`--once`，cron 友好）/ 常驻循环双模式；入口 `scripts/scheduler.py`
- 设计中的 Redis 优先级队列由调度器内优先级替代（当前 asyncio 单进程足够，Redis 队列为水平扩展预留）

### 6.2 归一化与实体抽取

```python
# packages/adjudication/src/extract.py
class OrderMatch(BaseModel):
    order_id: UUID
    confidence: float

class ExtractionResult(BaseModel):
    order_numbers: list[str] = []      # 可多个
    order_match: OrderMatch | None = None
    customer_hint: str | None = None
    needs_human: bool = False          # 抽取到订单号但匹配失败 → True
```

策略（级联，✅ 已实现 `extract_order`）：
1. **正则层**：已知格式（亚马逊 `\d{3}-\d{7}-\d{7}`、店铺订单前缀）+ 上下文词（"order #"、"invoice"）
2. **LLM 层**：非标写法（"my order 1234567"、eBay 纯数字等多平台格式），排除快递单号；正则未命中才调用（带 trace）
3. **校验**：抽取结果必须能回查到订单；多个候选取置信度最高者；**匹配失败 → 邮件自动回复（LLM 生成）或直接 escalated**，禁止猜测

**意图信号抽取（✅ 已实现 `_extract_signals`）**：六信号 + 问题概括：

```jsonc
{
  "reports_lost": false,       // 声称未收到
  "reports_damage": false,     // 报告破损
  "wants_return": false,       // 退货意愿（非缺陷原因）
  "address_error": false,      // 地址错误
  "refused": false,            // 拒收/拒绝签收
  "threatens_review": false,   // 威胁差评/投诉
  "issue_hint": ""             // 问题概括（英文 ≤15 词）
}
```

- 正则快路径（零 LLM 成本，只覆盖高置信措辞）；全部未命中才调 LLM 语义分类（口语/拼写错误/多语言）
- sha256 内容缓存 + 失败降级为纯正则结果；信号入 `SIGNAL_ANALYSIS` 证据链，UI 按标签中文展示

### 6.3 证据采集

`evidence_collecting` 阶段产出统一 `EvidenceBundle`：

```python
# packages/core/models.py
@dataclass
class EvidenceBundle:
    order: OrderSnapshot | None
    shipments: list[ShipmentWithEvents]
    logistics_analysis: LogisticsAnalysis    # 规则引擎输出，见下
    images: list[ImageAnalysis]              # 每张图分析结果
    messages: list[MessageRecord]            # 原文 + 翻译
    buyer_profile: BuyerRisk | None
```

**物流分析（纯规则，零 LLM 成本）**：

```python
# packages/rules/src/logistics.py
@dataclass
class LogisticsAnalysis:
    anomalies: list[LogisticsAnomaly]      # 见规则表
    delivered: bool
    delivered_at: datetime | None
    delivery_proof: DeliveryProof          # 签名/地址/照片
    time_in_transit_days: int | None

class LogisticsAnomaly(TypedDict, total=False):
    type: Literal[
        "no_pickup_48h", "stalled_7d", "delivery_failed", "returned_to_sender",
        "delivered_but_claimed_lost",   # 签收 vs 买家声称未收到
        "late_damage_report",           # 只作置信度下调信号
    ]
    last_event_at: datetime | None      # stalled_7d
    location: str | None                # stalled_7d
    reason: str | None                  # delivery_failed
    days_after_delivery: int | None     # late_damage_report
```

**图片分析（多模态 LLM）**：输出

```jsonc
{
  "image_sha256": "...",
  "has_damage": true,
  "damage_type": "cracked_case | broken_part | liquid_leak | dent | none_visible",
  "damage_severity": "minor | moderate | severe",
  "package_damage_visible": true,     // 外包装破损可见
  "confidence": 0.88,
  "summary_en": "Crack on the top-right corner of the case..."
}
```

交叉验证：`damage_report_delay = now - deliveredAt`；`delay > 3d` → 证据充分度扣分（进风险评分）。

**翻译**：入站消息统一翻译为英文（目标语言 = 店铺工作语言），缓存 `sha256(text) → translation` 防重复调用。

### 6.4 判定引擎

**第一层：规则引擎（确定性，先执行）**

决策表（`packages/rules/src/adjudicate.py`），按优先级匹配，命中即出结论：

| # | 条件 | 判定 | 动作建议 |
|---|---|---|---|
| R1 | 已签收 + 签收证明完整 + 买家称未收到 | buyer（争议）| 发送签收证据 + 建议买家确认 |
| R2 | 物流异常（无揽收/停滞）+ 在途 | seller/carrier | 物流调查或退款 |
| R3 | 派送失败 + 地址错误（买家提供） | buyer | 拒绝退货/重新派送需买家付费 |
| R4 | 买家拒收 / 超退货窗口（如 >30 天）改变主意 | buyer | 拒绝模板 |
| R5 | 破损 + 图片证据 + 运输窗口内报告 | seller | 补发或退款 |
| R6 | 政策硬性条款命中（类目规则等） | 按条款 | 按条款 |
| R7 | **退回寄件人**：地址错误/拒收 → 买家责任拒绝；破损退回 → 卖家退款（人工）；无法投递 → 卖家退款（人工，引用 undeliverable 条款） | buyer / seller | reject / refund |

规则输出：`{ liability, action, policy_ids: [...], confidence: 1.0, source: 'rule:R5' }`

**第二层：LLM 裁决器（规则未命中才调用）**

输入构造（prompt 见 §9）：买家消息（翻译后）+ 订单摘要 + 物流分析摘要 + 图片分析 + RAG top-5 条款（带原文）。

输出契约（JSON Schema，解析失败 = 转人工）：

```jsonc
{
  "issue_type": "damaged",
  "liability": "seller",
  "confidence": 0.87,
  "policy_citations": [{ "chunk_id": "...", "policy_id": "amz-us-return-5.1", "relevance": "..." }],
  "suggested_action": "replacement | refund | reject | investigate | escalate",
  "needs_human": false,
  "reason_en": "...",       // 英文理由（可直接进邮件）
  "reason_zh": "..."        // 内部备注
}
```

**RAG 检索**：

```
query = 拼接(issue_type 描述, 站点, 类目, 关键事实)
→ pgvector 余弦相似度 top-5，score > 0.72 才算命中
→ 命中不足 / 置信度不足 → needs_human = true
```

- 只检索该店铺 `marketplace` 的**当前生效版本**（`effective_from <= today <= effective_to`）
- 每条引用带 `policy_id`，证据链里必须落库（`evidence_type = 'policy_citation'`）

### 6.5 风险评分与分流

```python
# packages/risk/src/score.py
# 默认权重（stores.config 可覆盖）
WEIGHTS = {"amount": 0.30, "buyer": 0.25, "evidence": 0.20, "policy": 0.15, "sentiment": 0.10}

risk = (WEIGHTS["amount"]     * amount_score(amount, store.auto_refund_limit)
        + WEIGHTS["buyer"]    * buyer_risk_score(profile)          # 0~1
        + WEIGHTS["evidence"] * (1 - evidence_score(bundle))      # 证据越弱分越高
        + WEIGHTS["policy"]   * (1 - verdict.confidence)
        + WEIGHTS["sentiment"] * (1 if verdict.threatens_review else 0))

band = "green" if risk < 0.35 else "yellow" if risk < 0.65 else "red"
```

**硬闸门（先于评分，命中直接 red）**：

| 闸门 | 条件（默认值，可配置） |
|---|---|
| G1 金额 | 建议赔付金额 > store 配置 `autoRefundLimit`（默认 $100） |
| G2 恶意嫌疑 | 买家近 90 天 A-to-Z ≥ 2 次，或 90 天退款率 > 30% |
| G3 证据不足 | 破损/丢件指控但无物流证据或图片证据 |
| G4 政策模糊 | 无 policy_citation，或置信度 < 0.6 |
| G5 特殊 SKU | SKU 在 `manualReviewSkuList`（高价/易碎/新品） |

**分流**：green → `auto_executing`；yellow → `awaiting_human`（带建议）；red → `awaiting_human`（强制）。

### 6.6 执行器

统一接口 + 幂等键（`case_id + action_type + payload 指纹`），执行前 `INSERT ... ON CONFLICT DO NOTHING` 防重。

| 执行器 | 逻辑 | 失败处理 |
|---|---|---|
| `refund` | 校验金额 ≤ 剩余额度（单 case 已退合计 + 本次）→ SP-API Refund → 记录 | 重试 3 次（指数退避）→ escalated |
| `replacement` | 库存检查（ERP/库存 API）→ 创建补发单 → 生成新追踪号 → 触发 `email` | 无库存 → 转人工建议退款 |
| `email` | 模板渲染（见下）→ 经渠道发送（站内信走 SP-API Messaging 且模板合规）| 重试 3 次 → escalated |
| `a2z_defense` | 组装辩护文档（时间线 + 签收证据 + 政策引用）→ 提交 | 见 A2Z 适配器说明 |
| `reject_return` | 生成拒绝理由（附政策条款原文）→ 提交平台 | 重试 3 次 → escalated |

**邮件模板引擎**：预编译模板（Jinja2，Python 原生；若团队已有前端也可保留 React Email 独立渲染服务），变量注入，按 `store.locale` 选择语言；**正文 = 模板骨架 + 裁决器产出的英文理由/证据段落**，禁止 LLM 自由生成整封邮件（合规与一致性）。草稿阶段（yellow）邮件不直接发送，随交接包给人工确认。

**A2Z 提交适配器（诚实说明）**：亚马逊暂无完全开放的 A-to-Z 索赔提交 API。实现为策略模式：

```
策略1: 官方/第三方 API（若店铺使用支持索赔的 ERP，如部分版本店小秘/易仓）
策略2: 生成辩护文档包 + 引导人工一键上传（工作台内嵌提交清单）
```

文档包包含：索赔号、订单号、时间线、签收证据、政策引用、建议辩护要点——人工 1 分钟可提交，胜率依赖证据完整度。

### 6.7 人工工作台与交接包

**交接包结构**（`cases.handoff`）：

```jsonc
{
  "summary_zh": "买家 6/8 报破损，金额 $25.99，签收 6/5，图片分析确认外壳裂纹(0.9)，政策引用 amz-us-return-5.1",
  "timeline": [{"ts": "...", "event": "..."}],
  "suggested_liability": "seller",
  "suggested_action": "refund",
  "confidence": 0.87,
  "draft_reply_en": "Dear ..., we are sorry...",   // 草稿，可编辑
  "evidence_refs": ["evidence_id..."],
  "risk_flags": ["G3: 签收12天后报破损，图片模糊"]
}
```

**工作台 API**（人工操作经过统一鉴权、店铺隔离与角色检查）：

| 端点 | 说明 |
|---|---|
| `POST /api/v1/auth/login` / `GET /api/v1/auth/me` / `GET /api/v1/auth/config` | 账密登录签发 HS256 JWT、当前用户会话及认证/双审配置发现 |
| `POST /api/v1/cases/:id/review` | body: `{decision: confirmed\|modified\|rejected, action?, amount?, note?}`。`agent`/`supervisor`/`admin` 可提交；高额退款（默认 `≥ $100` 且开启双审）首次提交进入 `pending_second_approval`，由另一名 `supervisor`/`admin` 二审确认后执行 |
| `POST /api/v1/cases/:id/a2z-defense` | 生成（`dry_run=true`）或提交（`dry_run=false`）A-to-Z 索赔抗辩函并记录审计日志 |
| `GET /api/v1/cases/:id/attachment?uri=...` | 校验店铺隔离及案件证据归属后，安全代理返回买家举证图片字节流 |

每次 review 落 `human_reviews` 表，并支持通过 `scripts/export_bad_cases.py` 自动去重脱敏导出 → 学习闭环消费。

### 6.8 报表（weekly report）

**✅ 已实现**：`packages/repo/src/asda_repo/reports.py` + `scripts/weekly_report.py` + `apps/api/src/asda_api/routes/reports.py`：

- 聚合口径：周 = 周一 00:00 ~ 周日 23:59:59（UTC，按 `cases.created_at`，接口按用户 `store_id` 过滤）
- 维度：issue_type（原因） / liability（责任方） / channel（渠道） / status（处理状态）+ 各自占比
- 环比：上周案件总量 + 各原因增减（`issue_delta`）
- 退款金额：`actions` 表 `action_type='refund' AND status='success'` 求和（自动 + 人工确认都算）
- 输出：`render_markdown()` / `render_csv()` → `data/reports/weekly-<start>-<end>.md/.csv`；同时工作台提供 `GET /api/v1/reports/weekly`（JSON/CSV）与 `GET /api/v1/reports/weekly/history`（持久化到 `weekly_report_snapshots`）及前端周报抽屉与 CSV 导出。

```bash
.venv/bin/python scripts/weekly_report.py              # 本周
.venv/bin/python scripts/weekly_report.py --week 2025-07-27   # 指定周（周日日期）
```

**⏳ 待扩展**：SKU 维度高破损率主动预警推送（破损率 >5% / 环比 >50% 置顶推送）可在此基础上进一步扩展。

### 6.9 学习闭环与去重

- **case 去重/合并**：同一 `order_id + issue_type` 新事件 → 幂等去重与终态短路
- **反馈回灌**（✅ 已实现 `scripts/export_bad_cases.py`）：`human_reviews` 修改/拒绝样本自动脱敏去重导出为 JSONL，并纳入 `scripts/eval_runner.py` 黄金评估回归
- **漏判熔断**：流水线支持按最近人工覆盖率超过阈值（默认 `1%`）自动从全自动降级为 `copilot` 建议模式

---

## 7. API 设计（REST）

Base path：`/api/v1`（健康/监控探针在根路径）。认证：HS256 JWT / 静态 Bearer Token，支持 4 角色 RBAC（`viewer`/`agent`/`supervisor`/`admin`）与 `store_id` 多店铺隔离。

### 7.1 认证与 Case 生命周期

```
GET    /api/v1/auth/config        # 认证开关、双人审批阈值与演示账号清单
POST   /api/v1/auth/login         # 账密登录签发 HS256 JWT
GET    /api/v1/auth/me            # 当前登录主体信息
GET    /api/v1/cases              # 列表：?status=&risk_band=&channel=&platform=&store_id=&limit=
GET    /api/v1/cases/:id          # 详情（含证据链、判定、交接包）
GET    /api/v1/cases/:id/handoff  # 交接包
GET    /api/v1/cases/:id/attachment?uri=  # 带归属校验的举证图片/附件代理
POST   /api/v1/cases/:id/review   # 人工复核（支持高额双主管二审）
POST   /api/v1/cases/:id/a2z-defense      # A-to-Z 抗辩函草稿生成与提交
```

### 7.2 运营与可观测探针

```
GET    /api/v1/reports/weekly?store_id=&week=&format=json|csv
GET    /api/v1/reports/weekly/history     # 历史周报快照查询
GET    /healthz                           # 存活探针
GET    /readyz                            # 就绪探针（校验 Postgres 连接池）
GET    /metrics                           # Prometheus 指标暴露
```

### 7.3 异步队列解耦（Scheduler Producer / Worker Consumer）

```
# 队列后端可通过 ASDA_QUEUE_BACKEND 切换 inline / memory (MemoryTaskQueue) / redis (RedisStreamsTaskQueue)
# Scheduler (scripts/scheduler.py) 按通道推送标准化入站事件至队列，Worker (scripts/worker.py) 运行 EventWorker 消费并 ack
```

---

## 8. LLM 交互契约

### 8.1 模型与调用成本

| 任务 | 模型类型 | 每 case 调用次数 |
|---|---|---|
| 实体抽取（LLM 兜底层） | 文本 | 0~1（正则命中则为 0） |
| 意图信号（LLM 兜底层） | 文本 | 0~1（正则快路径命中则为 0；sha256 缓存） |
| 翻译 | 文本 | 1（缓存命中则 0） |
| 图片分析 | 多模态 | 每图 1（sha256 缓存去重） |
| 裁决 | 文本 | 0~1（规则命中则为 0） |
| 辩护函证据段落 | 文本 | 0~1（✅ 已实现 `build_a2z_defense_letter` + `/a2z-defense` 接口与工作台交互） |

估算：约 $0.01–0.05 / case（GPT-4o 级别），日 100 case ≈ $5/天；规则引擎命中率越高成本越低——这是"规则优先"的额外收益。

### 8.2 裁决器 Prompt（模板要点）

```
System:
你是亚马逊多站点资深售后合规专员。只依据提供的证据与政策条款判定，
禁止臆测、禁止编造政策。输出必须符合给定 JSON Schema。
规则：
1. 每个判定必须引用至少一条政策条款(chunk_id)；无法引用时 confidence=0 且 needs_human=true
2. 只区分 buyer/seller/carrier/undetermined 四种责任
3. 买家威胁差评、要求额外补偿时 needs_human=true
4. 金额超过 {store.autoRefundLimit} 时 needs_human=true

User（结构化输入）:
- 店铺市场: amazon_us
- 买家消息(英译): ...
- 订单摘要: {金额, 商品, 下单/签收日期}
- 物流分析: {delivered, 异常列表, 运输天数}
- 图片分析: [{has_damage, damage_type, confidence}]
- 政策条款: [{chunk_id, policy_id, 内容}]
```

输出校验：json.loads → pydantic 校验（instructor 可直接把输出 schema 绑定到调用，校验失败自动重试）→ 仍失败转人工。

### 8.3 图片分析 Prompt

```
你是运输损坏鉴定员。判断图片中商品/外包装是否存在运输破损。
输出: has_damage, damage_type, damage_severity, package_damage_visible, confidence, summary_en。
无法判断时 confidence 必须 < 0.5。
```

### 8.4 质量保障（LLM 层）

- 所有调用带 `temperature=0`（裁决/抽取），翻译可 0.2
- 输出 schema 强校验；失败计数进可观测性
- prompt 与 schema 版本化（`verdict_schema_v3`），随评估集回归
- 缓存层：翻译/图片分析按内容 sha256 缓存（Redis，TTL 90 天）

---

## 9. 错误处理、重试与降级

| 场景 | 策略 |
|---|---|
| 队列消费失败 | arq 重试：指数退避（max_tries=5）→ 死信记录 → 告警 |
| 执行器失败 | 幂等键保证重试安全；3 次后 case → escalated |
| LLM 超时/限流 | 重试 2 次 + 降级：裁决失败 → 转人工；翻译失败 → 用原文 |
| SP-API 限流 | 遵守 `x-amzn-RateLimit-*` 头，指数退避；令牌刷新失败告警 |
| 物流 API 不可用 | 用上次缓存的轨迹；无轨迹 → 证据不足信号 → 风险加分 |
| 外部依赖全挂 | 入站事件落队列不丢；DB 是唯一事实源 |

**降级铁律：任何不确定 → 转人工，绝不静默跳过。**

---

## 10. 可观测性与告警

**已落地可观测基础设施**：
- Prometheus 指标端点 `GET /metrics`（覆盖 HTTP 请求耗时/状态分布、流水线阶段耗时、规则/LLM 判定计数、动作结果、安全事件等）
- 结构化审计日志（`asda.audit`，自动绑定 `request_id`，记录登录、人工复核、A2Z 提交与动作执行结果）
- 可选 Trace 回调接入（`langfuse_enabled` / `otel_enabled`），每个 case 的 `llm_call` 证据全程入库可回放

**告警模板**：已在 `deploy/monitoring/alerts.yml` 与 `deploy/monitoring/dashboard.json` 中提供 Prometheus 告警规则与 Grafana 看板模板。

---

## 11. 安全与合规

- **工作台认证与 RBAC**：支持静态 Token 与 HS256 JWT（`sign_jwt_hs256`/`verify_jwt_hs256`），4 级角色（`viewer`/`agent`/`supervisor`/`admin`），按 `store_id` 隔离数据，高额退款开启双主管二审；图片附件接口校验证据归属防越权
- **最小权限与限流**：Agent 退款/补发独立于人工校验（单笔/日累计限额），接口支持滑动窗口 RPM 限流（`rate_limit_rpm`）与日 Token 预算熔断（`daily_token_budget`）
- **PII 脱敏与防注入**：支持送入 LLM 前自动脱敏邮箱/手机/姓名等 PII（`llm_pii_redaction`），并通过 `PromptGuard` 检测阻断越权提示注入（`off`/`audit`/`block`）
- **生产配置自检**：非开发环境启动强制校验数据库非默认凭据、鉴权与 JWT 密钥、CORS 禁用 `*` 与 `auto_reply_unmatched_email` 安全开关

---

## 12. 配置与阈值

```jsonc
// stores.config（每店可覆盖全局默认）
{
  "autoRefundLimit": 100,          // USD 或其他货币
  "dailyRefundLimit": 2000,
  "maxRefundPerCase": 150,
  "manualReviewSkuList": ["SKU-X"],
  "a2zResponseHours": 72,
  "damageReportGraceDays": 3,      // 签收后几天内报破损算"运输窗口"
  "riskWeights": { "amount": 0.30, "buyer": 0.25, "evidence": 0.20, "policy": 0.15, "sentiment": 0.10 },
  "hardGates": { "G1": true, "G2": true, "G3": true, "G4": true, "G5": true },
  "locale": "en_US",
  "notificationEmail": "ops@..."
}
```

全局默认集中在 `packages/core/src/config.py`（pydantic-settings 加载环境变量）；**阈值改动走迁移记录，审计可追溯**（防止悄悄放宽退款限制）。

---

## 13. 测试与质量

| 层 | 内容 |
|---|---|
| 单元 | 规则决策表全分支、风险评分边界（含硬闸门）、幂等键、状态机非法迁移 |
| 集成 | WireMock 模拟 SP-API/物流 API；真实 Postgres 测试库跑迁移 + 全流程 case（破损自动补发、A2Z 辩护、转人工） |
| 评估回归 | `data/eval/*.jsonl` + `scripts/eval_runner.py`（`make eval`）与 `scripts/export_bad_cases.py`（Bad Case 自动回流导出） |
| 影子对比 | 四阶段灰度模式（`shadow`/`copilot`/`canary`/`full`）+ 误判率超限自动降级熔断 |
| 安全 | JWT/RBAC 权限隔离、附件越权访问、退款限额边界、Prompt 注入、RPM 限流、Token 预算与 XSS 防护测试（全仓 177 测试） |

质量门禁：`ruff` + `mypy`（58 个源文件零错误）+ `pytest`（177 个用例）+ `make eval` 离线回归。

---

## 14. 部署与发布

**本地**：`docker compose -f infra/docker-compose.yml up -d`（postgres+pgvector、redis、mailpit），配合 `scripts/run_live_workbench.py`（真实库联调）或 `scripts/run_demo_workbench.py`（零依赖演示）。

**容器与生产模板**：根目录 `Dockerfile`（多阶段构建、非 root 运行）、`deploy/k8s/{deployment,ingress,hpa}.yaml`、`deploy/monitoring/{alerts.yml,dashboard.json}` 与 `scripts/backup_db.sh`（支持 Postgres 连接池大小/溢出/回收调优及优雅停机排空）。

**发布流程**：
1. 迁移先行（`db/migrations`，向后兼容）
2. 评估回归绿 → 部署 worker/api
3. 灰度：按 store 百分比切流量；监控漏判率与退款事故告警
4. 回滚：`actions` 可 reverted（退款可退回、补发可取消、邮件只能补发澄清——邮件类动作回滚 = 记录 + 人工跟进）

---

## 15. 里程碑

| 里程碑 | 范围 | 验收 | 状态 |
|---|---|---|---|
| M1 骨架 | 仓库、迁移、Case 模型、状态机、API 骨架、docker-compose | 手工建 case 全流程跑通（mock 依赖） | ✅ |
| M2 接入与证据 | email + SP-API 订单/消息 + 物流适配器 + 图片分析 | 真实邮件 → case 证据链完整 | ✅（邮件/物流/图片分析全部完成） |
| M3 判定 | 规则引擎 + RAG 政策库 + 裁决器 + 离线评估集 | 评估集回归通过（`scripts/eval_runner.py`） | ✅ |
| M4 风险与执行 | 评分/闸门 + 退款/部分退款/补发/A2Z 申诉/邮件执行器 + 幂等 | 模拟环境自动闭环且幂等防重 | ✅ |
| M5 人工工作台 | 重构工作台 UI + 交接包 + JWT/RBAC + 店铺隔离 + 双人复核 + 图片预览 + 回流 | 角色权限清晰，人工 3 分钟内完成复核 | ✅ |
| M6 报表与审计 | 周报 API/快照 + Prometheus 指标 + 审计日志 + Bad Case 回流 | 周报与审计数据齐全，告警模板就绪 | ✅ |
| M7 灰度上线 | 影子 → 建议 → 金丝雀 → 全自动四阶段模式 + 误判熔断 | 机制已内置实现，待接真实商家生产流量切流 | 🔶 |

---

## 16. 关键风险与对策

| 风险 | 对策 |
|---|---|
| 自动退款事故 | 限额三重检查 + 审计可回滚 + 硬闸门不可绕过 + 灰度 |
| LLM 幻觉政策 | 判定必须引用 policy_id，无引用即转人工；RAG 检索阈值 0.72 |
| 平台 API 变化 | connector 适配层隔离；SP-API 变更订阅；A2Z 提交走策略模式 |
| 漏判（该转人工没转） | 周抽样审计 + 漏判率红线 1% + 规则收紧触发 |
| 恶意买家薅羊毛 | 买家风险画像（A2Z 次数/退款率）+ G2 硬闸门 + 拒绝对话模板 |
| 政策更新滞后 | 政策文档版本化 + 生效日期校验 + 运营每季度核对清单 |

---

## 17. 多平台扩展（非亚马逊）

### 17.1 架构事实：平台无关性已内建

设计中的平台特有能力只存在于三个隔离点，其余全部复用：

| 平台特有 | 隔离位置 | 换平台时的工作量 |
|---|---|---|
| 订单/消息/纠纷事件获取 | `Connector` 接口（poll/ack） | 新写 1 个 connector |
| 平台政策 | `policy_documents.marketplace` 命名空间 + 版本化 | 政策入库（内容工作） |
| 退款/回复/举证执行 | 执行器 adapter（策略模式） | 每动作 1 个 adapter |
| 响应时限/金额阈值/语言 | `stores.config` + 全局默认 per-marketplace | 配置项 |

复用不动的部分：Case 状态机、统一事件 schema、物流聚合与异常规则（R1–R6 大部分）、图片分析、LLM 裁决器、风险评分与硬闸门、人工工作台、交接包、周报、学习闭环、可观测性。

**物流层天然跨平台**：轨迹来自物流商（USPS/DHL/云途/燕文/极兔…）而非平台，AfterShip/17TRACK 聚合后写入 `shipments`/`tracking_events`——丢件/破损/签收判定规则 100% 复用。

### 17.2 平台适配矩阵

| 平台 | 订单/消息 API | 纠纷机制 | 退款执行 | 接入难度 | 备注 |
|---|---|---|---|---|---|
| 亚马逊 | SP-API | A-to-Z 索赔（72h 时限） | SP-API Refund | 基准 | 本设计基准 |
| eBay | Trading API / Buy API | eBay 买家保障 case（INR=未收到、INAD=与描述不符），响应时限约 3 个工作日 | 退款 API | 中 | INR → `lost`，INAD → `not_as_described`；妥投轨迹对卖家友好 |
| 速卖通 AliExpress | Open Platform | 纠纷系统（dispute），举证窗口短（约 5 天） | 退款 API | 中 | 举证时限告警必须加急 |
| Wish | Merchant API | 买家退款请求 | API | 中 | 政策对买家偏宽松，风险参数需单独调 |
| Temu 半托管 | 半托管商家 API | 售后由平台主导，卖家举证 | 有限 | 中 | 全托管模式卖家不接触买家，**无需本系统** |
| Shopify/独立站 | Admin API | 无平台仲裁；纠纷在支付侧：PayPal 争议（20 天）、Stripe/信用卡拒付 chargeback | Shopify 退款 API（自主） | 低 | 独立站无"平台抽走钱"风险，退款是自家钱，策略可更灵活 |
| Etsy | Open API v3 | Etsy 买家保障 case | API | 中 | — |
| TikTok Shop | 商家 API | 售后/纠纷工单 | API | 中 | — |

**重要区分**：两类纠纷流程——
1. **平台仲裁索赔**（A2Z / eBay case / PayPal dispute / chargeback）：有硬性响应时限，输了平台直接扣款 + 影响绩效 → 时限监控告警是共同刚需
2. **卖家自主售后**（邮件 / 站内信 / 退货申请）：无仲裁者，策略自由度高，退款损失可控 → 自动化阈值可放宽

设计里两者统一进 case 管道，差异只体现在 `stores.config` 的时限与金额参数上。

**售后五能力 API 明细**（本项目 connector 需要实现的能力，按平台列具体 API 体系；✅ 官方 API 支持 / 🔶 部分或受限 / ❌ 无）：

| 平台 | 官方 API 体系 | 订单查询 | 买家消息 | 退货工单 | 纠纷/索赔 | 退款执行 |
|---|---|---|---|---|---|---|
| 亚马逊 | Selling Partner API | ✅ | ✅ | ✅ | ✅ A-to-Z | ✅ |
| eBay | Sell API + Post-Order API | ✅ | ✅ 会员消息 | ✅ Post-Order | ✅ Case API | ✅ |
| TikTok Shop | Partner API（卖家端） | ✅ | ✅ 客服消息 | ✅ | ✅ 争议 | ✅ |
| Shopee | Open Platform | ✅ | ✅ 聊聊 Chat | ✅ | 🔶 需卖家中心 | ✅ |
| 速卖通 AliExpress | Open Platform | ✅ | ✅ | ✅ | ✅ 纠纷 | ✅ |
| Lazada | Open Platform | ✅ | ✅ IM | ✅ RMA | 🔶 | ✅ |
| 美客多 Mercado Libre | Mercado Libre API | ✅ | ✅ | ✅ | ✅ claims | ✅ |
| 沃尔玛 Walmart | Marketplace API | ✅ | 🔶 仅邮件 | ✅ | 🔶 | ✅ |
| Wish | Merchant API | ✅ | ✅ | 🔶 | ❌ | ✅ |
| Etsy | Open API v3 | ✅ | ✅ 对话 | ✅ | 🔶 | ✅ |
| Temu 半托管 | 半托管 OpenAPI | ✅ | ❌ | 🔶 有限 | ❌ 平台全权 | ❌ 全托管 |
| Shein | 半托管卖家 API | 🔶 有限 | ❌ | ❌ | ❌ | ❌ |

**接入分档**：
- **第一梯队（售后链路完整，值得接）**：eBay（接口最成熟，与亚马逊结构最像）、TikTok Shop（新流量，退货/争议/客服消息齐全）、速卖通 / Shopee（开放平台文档规范）
- **第二梯队（能用但有限制）**：美客多（拉美主战场）、Lazada、沃尔玛（消息通道弱，客服只能邮件）
- **不建议**：Temu 全托管（卖家无售后权，平台全权处理；仅半托管部分可用）、Shein（开放度最低）、Wish（平台衰退）

### 17.3 新增平台的标准步骤（checklist）

1. **建 store**：`marketplace=ebay`（等），命名空间隔离自动生效
2. **写 connector**：订单增量拉取 + 站内消息 + 纠纷事件 → 复用统一事件 schema（`event_id/channel/channel_ref/text/attachments/order_hint`）
3. **纠纷类型映射**：平台纠纷事件 → 现有 `issue_type` 枚举（INR→lost；INAD→not_as_described；damaged→damaged），映射表放 `packages/core/src/enums.py`
4. **物流接入**：平台返回 tracking number → 走同一物流聚合 API，零新逻辑
5. **政策 RAG 入库**：该平台政策原文（分 doc_type/category/version），复用 `policy_documents` + chunk 脚本
6. **执行器 adapter**：退款 / 回复 / 举证各实现一个 adapter（A2Z 辩护函 → eBay case 响应 → PayPal 举证文档 → chargeback 证据包）
7. **风险参数 per-marketplace**：金额上限、响应时限、窗口期（如 eBay 妥投后 3 天报破损）
8. **评估集 + 影子模式**：每个 marketplace 独立评估集与灰度开关，指标达标才放开自动

### 17.4 平台差异点（规则与配置层要小心）

| 差异 | 影响 |
|---|---|
| 响应时限不同（72h / 3 工作日 / 20 天 / 5 天） | 时限监控表 per-marketplace，告警阈值分开 |
| 妥投认定标准不同 | 规则 R1（已签收）在 eBay 可加分（对卖家友好），在速卖通需更谨慎 |
| 站内信内容合规 | 各平台模板规则不同，模板引擎按 marketplace 选择模板族 |
| 多币种 | 表已带 `currency`；退款限额按币种配置（`stores.config.autoRefundLimit` 可覆盖） |
| 绩效处罚 | A2Z/eBay case 影响店铺绩效分 → 转人工阈值可更保守 |
| 各平台条款差异 | eBay 30 天善意退货 + INR/INAD 纠纷时限；TikTok Shop 售后政策按地区（美/英/东南亚）差异大；速卖通纠纷仲裁机制与 A-to-Z 差异大 → 政策条款按 marketplace 入库，R 规则保持平台无关骨架，引用全靠 RAG |

### 17.5 建议接入顺序（按性价比）

1. **eBay**（纠纷机制与亚马逊最像，规则复用率最高）
2. **PayPal/Stripe 拒付（独立站 + 平台店通用）**——支付侧纠纷是全渠道卖家的共同痛点，且举证模板化程度高
3. **速卖通**（举证时限短，Agent 的"自动生成举证"价值最大）
4. Wish / Etsy / TikTok Shop（按业务量排）

> 分档参考（按 API 能力完整度，与上面的接入顺序互补）：第一梯队 eBay / TikTok Shop / 速卖通 / Shopee（五能力齐全）；第二梯队美客多 / Lazada / 沃尔玛（有限制）；不建议 Temu 全托管 / Shein / Wish（见 §17.2 明细表）。

---

## 18. 业务实现卡点与对策

按对落地的影响分三梯队：硬卡点（决定自动化上限）→ 准确率难点 → 工程工作量。

### 18.1 硬卡点：决定自动化天花板

| # | 卡点 | 影响 | 应对 |
|---|---|---|---|
| H1 | **A-to-Z 索赔提交无官方开放 API**（SP-API 只覆盖订单/消息/退货/退款，响应与举证走 Seller Central 网页） | 自动申诉闭环断在"提交"一步，全自动率上限约 70-80% | 辩护证据包自动化（人工 1 分钟提交）；RPA 有账号合规风险，不建议；持续跟踪 API 更新 |
| H2 | **FBA 订单无外部物流轨迹**（亚马逊内部配送，17TRACK/AfterShip 查不到） | FBA 占比高的店铺，物流判定规则 R1-R5 大面积失效 | 证据采集按履约方式分流：FBA 走"退货原因码 + 政策条款"路径，FBM/自发货走完整物流证据链；**架构初期必须内置** |
| H3 | **政策知识库是持续运营成本**（政策按年更新、按站点/类目分化） | 铁律"无引用不自动动作"→ 知识库缺失直接表现为转人工率上升 | 政策入库工具化（半自动抓取 + 人工审核）；季度核对清单；知识库覆盖率纳入运营看板 |

### 18.2 准确率与安全难点

| # | 难点 | 应对 |
|---|---|---|
| A1 | 邮件脏数据：多语言混写、回复链引用、截图/PDF 附件、一单多问题 | 正则+LLM 级联抽取（已有）；邮件线程合并；PDF OCR 兜底；抽不中坚决转人工 |
| A2 | 图片识别置信度边界："运输破损 vs 人为损坏"只能给概率 | 低置信度强制转人工；签收时间窗交叉验证（已有）；人工判定回灌样本 |
| A3 | 买家风险画像冷启动：平台不提供 A-to-Z 历史，画像靠自建 | 冷启动期更保守（金额阈值下调、yellow 比例上调）；画像随 case 滚动更新 |
| A4 | 虚假妥投/地址争议：物流显示签收但买家称未收到，无法自证 | 规则判"buyer 争议"（R1）后人工仲裁；代收点签收可作申诉证据但胜率不稳 |

### 18.3 工程工作量（非卡点）

- LangGraph interrupt 与 DB 状态同步（人工确认后恢复 graph）——胶水代码，模式成熟
- 评估集冷启动：影子模式 2-4 周积累标注样本才能过灰度门禁 → 上线节奏前慢后快
- 72h 索赔时限 vs 人工队列积压：需要"时限感知升级"策略（临近时限的 yellow 自动置顶/按建议执行），属产品策略决策
- 并发性能非瓶颈（外部 API 主导），无需过早优化

**结论**：无"做不出来"的卡点；落地策略 = 半自动闭环 + 证据包，FBA/FBM 分流架构初期内置，知识库运营常态化。

---

## 19. 开发前准备清单（账号与资源）

### P0：阻塞开发（不办好无法连真实数据）

| 准备项 | 需要什么 | 谁提供/办理 | 提示 |
|---|---|---|---|
| 亚马逊卖家账号（专业版） | 专业销售计划（Professional，$39.99/月） | 公司已有或新开 | SP-API 要求专业卖家 |
| 亚马逊开发者账号 | Seller Central 注册开发者资料（Developer Profile） | 运营/技术配合 | **审核 1-3 天~2 周，最先启动** |
| SP-API 应用注册 | 创建应用 → LWA 客户端 ID/密钥 + 安全配置文件 | 开发者 | 选对权限 scope（orders/messaging/returns/refunds）；沙盒同步可用 |
| 店铺授权 | Seller Central 授权应用访问店铺数据 | 店铺 owner | 每店单独授权一次（一次性成本） |
| 物流聚合 API Key | 17TRACK / AfterShip 账号 + API key | 技术 | 免费层够开发；FBA 店铺可先不配 |
| LLM API Key | 多模态模型（图片分析）+ 文本模型 | 技术 | 企业付费账号，确认限流与预算 |
| 售后邮箱凭据 | 业务邮箱 IMAP（或 Gmail API OAuth） | 运营 | 生产用专用售后邮箱 |

### P1：可与开发并行

| 准备项 | 用途 | 提示 |
|---|---|---|
| SP-API 沙盒环境 | 开发联调 | 边界情况仍需真实数据验证 |
| 历史数据导出（订单/退货/索赔/站内信，近 3-6 个月） | 评估集 + 规则验证（冷启动燃料） | **越早越好，且要持续导出** |
| 政策知识库素材（首批约 20 条） | RAG 入库 | 官方政策页/卖家后台整理，按站点分 |
| 云资源（Postgres+pgvector/Redis/对象存储） | 生产环境 | 开发用 Docker 即可 |
| 域名 + HTTPS | webhook、人工工作台 | 现成域名即可 |

### P2：上线前（业务决策）

| 准备项 | 谁拍板 | 说明 |
|---|---|---|
| 退款授权与阈值（上限/日限额） | 业务负责人 | **书面确认，合规红线** |
| 人工工作台负责人与值班 SLA | 客服主管 | 72h 索赔时限对应排班 |
| 合规评审（GDPR/CCPA、存储区域、DPA） | 法务/DPO | 跨境数据处理声明 |
| 周报接收人 | 产品/供应链 | 推送对象与频率 |

### 启动顺序

```
第 1 周：注册开发者账号 + 建 SP-API 应用（等审核）
        ↕ 并行：仓库骨架 + 沙盒联调 + 导出历史数据
第 2-3 周：拿到授权 → 连真实数据（只读）→ 影子模式跑历史 case
第 4 周+：政策库整理 + 评估集标注 → 过灰度门禁
上线前：退款阈值书面确认 + 合规评审 + 客服值班流程
```

---

## 附：实现顺序建议（MVP 裁剪）

若资源有限，MVP 可按此裁剪：

1. **只接退货工单 + 站内信**（跳过邮件 IMAP），SP-API 一个凭据
2. **只做规则引擎**（R1–R5 决策表）——不接 LLM，破损/丢件判定全走规则 + 人工兜底
3. **执行器只做 refund + email**（模板）
4. **人工工作台 = 简单后台列表 + 确认按钮**
5. 周报先出 `by_issue + by_sku` 两张大表

MVP 即可覆盖"70% 简单售后自动化"的主要场景（丢件/破损/不喜欢退款），LLM 判定与 RAG 作为第二阶段增量接入。
