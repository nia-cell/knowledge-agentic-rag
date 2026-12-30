-- 仅对实际生成检索向量的子块建索引，旧模型仍可精确检索。
CREATE INDEX IF NOT EXISTS idx_chunks_hnsw_v4_1024
ON chunks USING hnsw ((embedding::vector(1024)) vector_l2_ops)
WITH (m = {m}, ef_construction = {construction})
WHERE chunk_type = 'child'
  AND embedding_model = 'text-embedding-v4'
  AND vector_dims(embedding) = 1024;

-- PostgreSQL 14+ 的表达式统计，避免把 vector_dims 等值条件估为极少命中。
CREATE STATISTICS IF NOT EXISTS chunks_embedding_dim_stats
ON (vector_dims(embedding)) FROM chunks;
