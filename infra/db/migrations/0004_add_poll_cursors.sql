-- 轮询游标（PollingScheduler 断点续拉）：每通道一条，key = 通道标识（messages/returns/claims/email）
CREATE TABLE poll_cursors (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
