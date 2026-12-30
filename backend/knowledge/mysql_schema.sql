CREATE TABLE IF NOT EXISTS knowledge_bases (
 id BINARY(16) PRIMARY KEY, name VARCHAR(100) NOT NULL UNIQUE, description TEXT NOT NULL,
 published_seq BIGINT NOT NULL DEFAULT 0, next_seq BIGINT NOT NULL DEFAULT 1,
 tail_document BINARY(16), created_at DATETIME(6) NOT NULL, updated_at DATETIME(6) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

CREATE TABLE IF NOT EXISTS documents (
 id BINARY(16) PRIMARY KEY, knowledge_base_id BINARY(16) NOT NULL, current_seq BIGINT,
 title TEXT NOT NULL, filename TEXT NOT NULL, file_type TEXT NOT NULL, file_path TEXT,
 status VARCHAR(24) NOT NULL, error_message TEXT, chunking_version TEXT, content_hash CHAR(64),
 version BIGINT NOT NULL, created_at DATETIME(6) NOT NULL, updated_at DATETIME(6) NOT NULL,
 INDEX doc_order(knowledge_base_id, created_at, id),
 INDEX doc_digest(knowledge_base_id, content_hash),
 FOREIGN KEY(knowledge_base_id) REFERENCES knowledge_bases(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

CREATE TABLE IF NOT EXISTS document_revisions (
 knowledge_base_id BINARY(16) NOT NULL, document_id BINARY(16) NOT NULL, seq BIGINT NOT NULL,
 version BIGINT NOT NULL, content LONGTEXT, parsed_content JSON, metadata JSON NOT NULL,
 PRIMARY KEY(document_id,seq), INDEX batch(knowledge_base_id,seq),
 FOREIGN KEY(knowledge_base_id) REFERENCES knowledge_bases(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS chunks (
 document_id BINARY(16) NOT NULL, seq BIGINT NOT NULL, chunk_id BINARY(16) NOT NULL,
 parent_id BINARY(16), chunk_type VARCHAR(8) NOT NULL, chunk_index INT NOT NULL,
 payload JSON NOT NULL, cache_key VARCHAR(128),
 PRIMARY KEY(document_id,seq,chunk_id), INDEX chunk_lookup(chunk_id),
 UNIQUE KEY chunk_position(document_id,seq,chunk_type,chunk_index),
 FOREIGN KEY(document_id,seq) REFERENCES document_revisions(document_id,seq) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS index_outbox (
 event_id BINARY(16) PRIMARY KEY, knowledge_base_id BINARY(16) NOT NULL, seq BIGINT NOT NULL,
 operation VARCHAR(24) NOT NULL, state VARCHAR(16) NOT NULL, attempts INT NOT NULL DEFAULT 0,
 error_message TEXT, created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
 UNIQUE KEY ordered_events(knowledge_base_id,seq), INDEX pending(state,updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS index_items (
 event_id BINARY(16) NOT NULL, document_id BINARY(16) NOT NULL, operation VARCHAR(16) NOT NULL,
 PRIMARY KEY(event_id,document_id),
 FOREIGN KEY(event_id) REFERENCES index_outbox(event_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS catalog_settings (
 setting_key VARCHAR(64) PRIMARY KEY, setting_value VARCHAR(128) NOT NULL
) ENGINE=InnoDB;
