CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS kb_index;
CREATE TABLE IF NOT EXISTS kb_index.catalog (
 singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), id uuid NOT NULL
);
CREATE TABLE IF NOT EXISTS kb_index.index_batches (
 knowledge_base_id uuid NOT NULL, seq bigint NOT NULL, event_id uuid UNIQUE NOT NULL,
 PRIMARY KEY(knowledge_base_id,seq)
);
CREATE TABLE IF NOT EXISTS kb_index.search_chunks (
 knowledge_base_id uuid NOT NULL, document_id uuid NOT NULL, id uuid NOT NULL,
 valid_from bigint NOT NULL, valid_to bigint, title text NOT NULL, parent_id uuid,
 chunk_type text NOT NULL DEFAULT 'child' CHECK(chunk_type='child'),
 chunk_index int NOT NULL, content text NOT NULL, page_number int, legacy_chunk_id text,
 heading_path jsonb, page_numbers jsonb, protected_terms jsonb,
 context_text text, retrieval_text text, retrieval_mode text, context_status text,
 fallback_reason text, context_metadata jsonb, embedding vector, embedding_model text,
 input_key text, signature text, counts jsonb,
 PRIMARY KEY(knowledge_base_id,id,valid_from), CHECK(valid_to IS NULL OR valid_to > valid_from)
);
CREATE UNIQUE INDEX IF NOT EXISTS search_current ON kb_index.search_chunks(id) WHERE valid_to IS NULL;
CREATE INDEX IF NOT EXISTS search_doc ON kb_index.search_chunks(knowledge_base_id,document_id);
CREATE INDEX IF NOT EXISTS search_inputs ON kb_index.search_chunks(document_id,input_key);
CREATE INDEX IF NOT EXISTS search_expired ON kb_index.search_chunks(knowledge_base_id,valid_to) WHERE valid_to IS NOT NULL;
