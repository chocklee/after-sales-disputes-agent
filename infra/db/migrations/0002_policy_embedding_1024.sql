-- embedding 维度对齐：本地环境使用 BAAI/bge-m3（1024 维），与 text-embedding-3-small（1536）不一致导致政策入库失败
-- 迁移器只执行一次；换回 OpenAI 1536 模型时需重建列（DROP + ALTER + 重入库）
ALTER TABLE policy_chunks ALTER COLUMN embedding TYPE vector(1024);
