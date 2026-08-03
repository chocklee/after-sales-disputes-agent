-- 0001_init.sql — 初始迁移（IMPLEMENTATION.md §4 数据模型）
-- 执行方式：asda_repo.apply_migrations（自动记录 schema_migrations）或 psql -f

-- 向量检索扩展（policy_chunks.embedding 依赖；pgvector/pgvector 镜像已内置）
CREATE EXTENSION IF NOT EXISTS vector;

-- ---------- 店铺与买家 ----------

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

CREATE TABLE customers (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  store_id      UUID NOT NULL REFERENCES stores(id),
  external_id   TEXT NOT NULL,                 -- 平台买家 ID
  email_hash    TEXT,                          -- 脱敏：sha256(email + salt)
  risk_profile  JSONB NOT NULL DEFAULT '{}',   -- {a2z_count_90d, refund_rate_90d, case_count_30d}
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (store_id, external_id)
);

-- ---------- 订单与物流（证据源快照） ----------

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

-- ---------- Case 与证据（核心） ----------
-- 注：status/risk_band 用 TEXT 而非 PG ENUM——应用层 StrEnum 已保证合法值，
-- TEXT 便于 ORM 映射与后续枚举演进（PG ENUM 变更需 ALTER TYPE）

CREATE TABLE cases (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  case_no       TEXT NOT NULL UNIQUE,          -- 如 'US-20250610-000123'
  store_id      TEXT NOT NULL,                 -- 店铺代码（如 'us-main'；业务标识，与 stores.code 对应）
  channel       VARCHAR(32) NOT NULL,          -- email|buyer_message|return_request|a2z_claim
  channel_ref   TEXT NOT NULL,                 -- 邮件UID/索赔号/退货号（幂等去重键：store+channel+ref）
  order_number  TEXT,                          -- 平台订单号（如 113-1234567-8901234）
  order_id      UUID REFERENCES orders(id),
  customer_id   UUID REFERENCES customers(id),
  issue_type    VARCHAR(32),                   -- lost|damaged|quality|not_as_described|wrong_item|other
  liability     VARCHAR(16),                   -- buyer|seller|carrier|undetermined
  status        TEXT NOT NULL DEFAULT 'open',
  risk_score    NUMERIC(5,3),
  risk_band     TEXT,
  verdict       JSONB,                         -- 裁决器完整输出
  handoff       JSONB,                         -- 交接包
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  closed_at     TIMESTAMPTZ,
  UNIQUE (store_id, channel, channel_ref)
);
CREATE INDEX idx_cases_status_band ON cases (status, risk_band);
CREATE INDEX idx_cases_created ON cases (created_at DESC);

CREATE TABLE evidence (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  case_id       UUID NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  evidence_type VARCHAR(32) NOT NULL, -- logistics_event|image_analysis|policy_citation|message_text|order_snapshot
  payload       JSONB NOT NULL,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_evidence_case ON evidence (case_id);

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

-- ---------- 动作与审计 ----------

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

CREATE TABLE human_reviews (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  case_id       UUID NOT NULL REFERENCES cases(id),
  suggested     JSONB NOT NULL,        -- Agent 当时的判定+草稿
  decision      VARCHAR(16) NOT NULL,  -- confirmed|modified|rejected
  modified_payload JSONB,              -- 人工修改后的结果
  reviewer      TEXT,
  reviewed_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------- 政策知识库（RAG） ----------

CREATE TABLE policy_documents (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  policy_id     TEXT NOT NULL UNIQUE,   -- 业务标识（如 amz-us-return-5.1），判定引用键
  marketplace   VARCHAR(32) NOT NULL,   -- amazon_us|amazon_de|...
  doc_type      VARCHAR(32) NOT NULL,   -- a2z_policy|return_policy|category_rule|message_policy
  category      VARCHAR(64),            -- 类目规则专用，NULL=通用
  version       INT NOT NULL,
  content       TEXT NOT NULL,
  effective_from DATE NOT NULL,
  effective_to  DATE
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
