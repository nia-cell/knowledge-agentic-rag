"""首次启动时从旧 ChromaDB 读取片段，迁移到默认知识库。"""
from collections import defaultdict
from pathlib import Path
from uuid import uuid5

import chromadb

from .database import DEFAULT_KB_ID


def migrate_legacy(db, conn, chroma_path, model):
    """保留历史片段文本、编号、向量和旧 ID，生成稳定的 UUID。"""
    if not (Path(chroma_path) / "chroma.sqlite3").is_file():
        return None

    client = chromadb.PersistentClient(
        path=chroma_path, settings=chromadb.Settings(anonymized_telemetry=False)
    )
    collections = client.list_collections()
    if not any(c.name == "knowledge_base" for c in collections):
        return None
    collection = client.get_collection("knowledge_base")
    data = collection.get(include=["documents", "metadatas", "embeddings"])
    groups = defaultdict(list)
    for old_id, content, meta, embedding in zip(
        data["ids"], data["documents"], data["metadatas"], data["embeddings"]
    ):
        meta = meta or {}
        title = meta.get("title", "历史文档")
        groups[title].append((old_id, content, meta, embedding))

    migrated = 0
    for title, records in groups.items():
        # 旧结构只存了标题和分块编号。同名且编号冲突时保留为独立文档，
        # 避免把不同原始文档错误合并。
        indices = [r[2].get("chunk_index", 0) for r in records]
        batches = [[r] for r in records] if len(set(indices)) != len(indices) else [records]
        for batch in batches:
            batch.sort(key=lambda row: row[2].get("chunk_index", 0))
            identity = ":".join(sorted(row[0] for row in batch))
            document_id = uuid5(DEFAULT_KB_ID, "legacy:" + identity)
            chunks = [
                {
                    "chunk_id": uuid5(document_id, row[0]),
                    "content": row[1],
                    "chunk_index": row[2].get("chunk_index", 0),
                    "embedding": row[3],
                    "embedding_model": model,
                    "legacy_chunk_id": row[0],
                }
                for row in batch
            ]
            migrated += db.insert_document(
                conn, DEFAULT_KB_ID, document_id,
                {"title": title, "filename": title, "file_type": "legacy", "content": None},
                chunks,
            )
    return migrated
