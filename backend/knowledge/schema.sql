CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS knowledge_bases (
    id UUID PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS documents (
    id UUID PRIMARY KEY,
    knowledge_base_id UUID NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    filename TEXT NOT NULL,
    file_type TEXT NOT NULL,
    file_path TEXT,
    content TEXT,
    parsed_content JSONB,
    status TEXT NOT NULL CHECK (status IN ('pending', 'parsing', 'indexing', 'completed', 'failed')),
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 兼容已经创建的数据库。
ALTER TABLE documents ADD COLUMN IF NOT EXISTS parsed_content JSONB;

CREATE INDEX IF NOT EXISTS documents_knowledge_base_idx ON documents (knowledge_base_id);

CREATE TABLE IF NOT EXISTS chunks (
    id UUID PRIMARY KEY,
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    parent_id UUID,
    chunk_type TEXT NOT NULL CHECK (chunk_type IN ('parent', 'child')),
    content TEXT NOT NULL,
    chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
    page_number INTEGER CHECK (page_number > 0),
    embedding vector,
    embedding_model TEXT,
    legacy_chunk_id TEXT UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (id, document_id),
    UNIQUE (document_id, chunk_type, chunk_index),
    FOREIGN KEY (parent_id, document_id) REFERENCES chunks(id, document_id) ON DELETE CASCADE,
    CHECK (parent_id IS NULL OR parent_id <> id),
    CHECK (chunk_type <> 'parent' OR (parent_id IS NULL AND embedding IS NULL)),
    CHECK ((embedding IS NULL AND embedding_model IS NULL)
        OR (embedding IS NOT NULL AND embedding_model IS NOT NULL
            AND vector_dims(embedding) IN (384, 1024)))
);

CREATE INDEX IF NOT EXISTS chunks_document_idx ON chunks (document_id);
CREATE INDEX IF NOT EXISTS chunks_parent_idx ON chunks (parent_id);

ALTER TABLE documents ADD COLUMN IF NOT EXISTS chunking_version TEXT;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS heading_path JSONB NOT NULL DEFAULT '[]';
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS page_numbers JSONB NOT NULL DEFAULT '[]';
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS protected_terms JSONB NOT NULL DEFAULT '[]';
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS start_offset INTEGER;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS end_offset INTEGER;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS table_header_repeated BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE chunks ADD COLUMN IF NOT EXISTS context_text TEXT;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS retrieval_text TEXT;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS retrieval_mode TEXT DEFAULT 'standard';
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS context_status TEXT DEFAULT 'legacy';
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS fallback_reason TEXT;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS context_metadata JSONB NOT NULL DEFAULT '{}';
CREATE TABLE IF NOT EXISTS context_cache (
    document_id UUID REFERENCES documents(id) ON DELETE CASCADE,
    cache_key TEXT NOT NULL,
    context_text TEXT NOT NULL,
    PRIMARY KEY (document_id, cache_key)
);

ALTER TABLE documents ADD COLUMN IF NOT EXISTS content_hash TEXT;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1);
CREATE INDEX IF NOT EXISTS documents_content_hash_idx ON documents(knowledge_base_id, content_hash);

CREATE TABLE IF NOT EXISTS service_initializations (
    name TEXT PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS bm25_versions (
    knowledge_base_id UUID PRIMARY KEY REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    version BIGINT NOT NULL
);

ALTER TABLE bm25_versions ADD COLUMN IF NOT EXISTS tail_document UUID;
CREATE TABLE IF NOT EXISTS bm25_snapshots (
    chunk_id UUID PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    signature TEXT NOT NULL,
    counts JSONB NOT NULL
);
