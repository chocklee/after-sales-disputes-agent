-- 0005_enterprise_hardening.sql — 企业级生产加固：放宽 actor 列长度 + 周报快照持久化表

ALTER TABLE actions ALTER COLUMN actor TYPE VARCHAR(128);
ALTER TABLE audit_logs ALTER COLUMN actor TYPE VARCHAR(128);

CREATE TABLE IF NOT EXISTS weekly_report_snapshots (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  store_code  TEXT NOT NULL,
  week_start  DATE NOT NULL,
  week_end    DATE NOT NULL,
  report      JSONB NOT NULL,
  markdown    TEXT NOT NULL,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (store_code, week_start)
);
