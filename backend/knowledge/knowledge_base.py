"""知识库业务层：三级数据、现有切片策略、向量与 BM25 独立召回。"""
import asyncio
import hashlib
import os
import json
import logging
import threading
from pathlib import Path
from typing import Any, Dict, List
from uuid import UUID, uuid4, uuid5

from chromadb.utils.embedding_functions import DefaultEmbeddingFunction
from rank_bm25 import BM25Okapi
from tokenizers import Tokenizer
from functools import cached_property

from ingestion.document_loader import DocumentLoader, DocumentParseError
from ingestion.contextualizer import Contextualizer, summary
from ingestion.models import ParsedDocument
from ingestion.chunker import ParentChildChunker, CHUNKING_VERSION
from ingestion.terminology import Terminology

from .database import Database, DEFAULT_KB_ID, vector_literal, DocumentConflict
from .embedding import DashScopeEmbeddingFunction
from .migration import migrate_legacy

logger = logging.getLogger(__name__)


class KnowledgeBase:
    # 旧 ChromaDB 遗留向量由该模型生成，迁移后按新模型重算。
    LEGACY_EMBEDDING_MODEL = "all-MiniLM-L6-v2"

    def __init__(self, database_url: str, legacy_chroma_path: str):
        self.db = Database(database_url)
        self.db.initialize()
        self.db.backfill_document_hashes()
        self._embedding_function = DashScopeEmbeddingFunction()
        self.EMBEDDING_MODEL = self._embedding_function.model
        self.EMBEDDING_DIMENSION = self._embedding_function.dimension
        # 本地模型只用于沿用现有切片策略的 token 计数，不再用于生成向量。
        self._tokenizer_function = DefaultEmbeddingFunction()
        self._lock = threading.RLock()
        self._upload_lock = threading.Lock()
        self.document_loader = DocumentLoader()
        self.terminology = Terminology()
        self.contextualizer = Contextualizer(self.db, self.token_count)
        self.upload_dir = Path(os.getenv("UPLOAD_DIRECTORY", str(Path(legacy_chroma_path).parent / "uploads")))
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        # 单进程服务重启时，之前未完成的上传可以重新提交。
        with self.db.connect() as conn:
            conn.execute("""UPDATE documents SET status = 'failed',
                         error_message = '服务中断，请重新上传文件', updated_at = now()
                         WHERE status IN ('pending', 'parsing', 'indexing')""")
        self._bm25_indexes = {}
        # 独立初始化标记与默认库同事务提交，默认库被删除后不会再次生成。
        with self.db.connect() as conn:
            first_boot = conn.execute("""INSERT INTO service_initializations(name)
                VALUES ('default_knowledge_base') ON CONFLICT DO NOTHING RETURNING name""").fetchone()
            created = None
            if first_boot:
                created = conn.execute(
                    """INSERT INTO knowledge_bases (id, name, description)
                       VALUES (%s, '默认知识库', '内置示例和已有知识文档')
                       ON CONFLICT (id) DO NOTHING RETURNING id""", (DEFAULT_KB_ID,)).fetchone()
            if created:
                migrated = migrate_legacy(self.db, conn, legacy_chroma_path, self.LEGACY_EMBEDDING_MODEL)
                if not migrated:
                    self._insert_documents(conn, DEFAULT_KB_ID, self._default_documents())
                logger.info("默认知识库初始化完成")
        for kb in self.db.list_knowledge_bases():
            self._rebuild_bm25_index(kb["id"])
        try:
            self._reembed_stale_chunks()
        except Exception:
            logger.exception(
                "旧子块向量重算失败，现有向量保持不变；修复后可调用 POST /knowledge/reindex-embeddings"
            )

    def _insert_documents(self, conn, kb_id, documents, prepared=None):
        added = 0
        self.db.require_knowledge_base(conn, kb_id)
        for doc in documents:
            title = doc["title"]
            content = doc["content"]
            filename = doc.get("filename") or title
            file_type = doc.get("file_type", "text")
            # 同一知识库内重复提交同一份文档时复用 ID。
            # 旧片段没有完整原始文档，迁移时独立生成 UUID。
            identity = json.dumps([title, filename, file_type, content], ensure_ascii=False)
            document_id = uuid5(kb_id, identity)
            if prepared is not None:
                document_id = doc["_document_id"]
            elif conn.execute("SELECT id FROM documents WHERE id = %s", (document_id,)).fetchone():
                continue
            if prepared is None:  # 内置示例不调用外部模型
                parsed = self.document_loader.from_text(title, content, file_type)
                records = self._chunk_records(document_id, parsed, False)
            else:
                parsed, records = prepared[document_id]
            added += self.db.insert_document(
                conn, kb_id, document_id,
                {"title": title, "filename": filename, "file_type": file_type, "content": content,
                 "parsed_content": parsed.model_dump()},
                records,
            )
            conn.execute("UPDATE documents SET chunking_version = %s WHERE id = %s", (CHUNKING_VERSION, document_id))
        return added

    def add_documents(self, documents, kb_id=DEFAULT_KB_ID, report=None):
        with self._upload_lock:
            pending = {}
            with self.db.connect() as conn:
                self.db.require_knowledge_base(conn, kb_id)
                for doc in documents:
                    title, content = doc["title"], doc["content"]
                    identity = [title, doc.get("filename") or title, doc.get("file_type", "text"), content]
                    did = uuid5(kb_id, json.dumps(identity, ensure_ascii=False))
                    digest = hashlib.sha256(content.encode("utf8")).hexdigest()
                    duplicate = conn.execute("""SELECT id FROM documents WHERE knowledge_base_id = %s
                        AND filename = %s AND content_hash = %s AND status = 'completed'""",
                        (kb_id, identity[1], digest)).fetchone()
                    if duplicate:
                        continue
                    occupied = conn.execute("SELECT id FROM documents WHERE id = %s", (did,)).fetchone()
                    did = uuid4() if occupied else did
                    pending[did] = {**doc, "_document_id": did}
            prepared = {}
            for did, doc in pending.items():
                parsed = self.document_loader.from_text(doc["title"], doc["content"], doc.get("file_type", "text"))
                prepared[did] = parsed, self._chunk_records(did, parsed)
            with self._lock:
                with self.db.connect() as conn:
                    added = self._insert_documents(conn, kb_id, pending.values(), prepared)
                self._bm25_indexes.pop(kb_id, None)
                self._rebuild_bm25_index(kb_id)
            if report is not None:
                report.update(document_ids=list(pending),
                              contextualization=summary([r for _, rows in prepared.values() for r in rows]))
            return added

    async def add_documents_async(self, documents, kb_id: UUID = DEFAULT_KB_ID):
        return await asyncio.to_thread(self.add_documents, documents, kb_id)

    @cached_property
    def _counting_tokenizer(self):
        # 使用本地 tokenizer 副本计数，关闭 padding 和静默截断。
        self._tokenizer_function._download_model_if_not_exists()
        tokenizer = Tokenizer.from_str(self._tokenizer_function.tokenizer.to_str())
        tokenizer.no_truncation()
        tokenizer.no_padding()
        return tokenizer

    def token_count(self, text):
        return len(self._counting_tokenizer.encode(text).ids)

    def make_chunker(self, parent_size=1500, child_size=400, child_overlap=60, parent_max_tokens=1024):
        return ParentChildChunker(parent_size, child_size, child_overlap,
                                  terminology=self.terminology, token_counter=self.token_count, max_tokens=256 - self.contextualizer.reserve,
                                  parent_max_tokens=parent_max_tokens)

    def _chunk_records(self, document_id, parsed, active=True):
        result = self.make_chunker().split(parsed)
        if not result.children:
            raise DocumentParseError("解析结果没有可入库的正文片段")
        parent_ids = {
            parent.chunk_index: uuid5(document_id, f"{CHUNKING_VERSION}:parent:{parent.chunk_index}:{parent.content}")
            for parent in result.parents
        }
        records = []
        for piece in [*result.parents, *result.children]:
            record = piece.model_dump(exclude={"parent_index"})
            record["chunk_id"] = parent_ids[piece.chunk_index] if piece.chunk_type == "parent" else uuid5(
                document_id, f"{CHUNKING_VERSION}:child:{piece.chunk_index}:{piece.content}")
            record["parent_id"] = parent_ids[piece.parent_index] if piece.parent_index is not None else None
            record["page_number"] = piece.page_numbers[0] if len(piece.page_numbers) == 1 else None
            records.append(record)
        children = records[len(result.parents):]
        parents = {r["chunk_id"]: r["content"] for r in records[:len(result.parents)]}
        self.contextualizer.enhance(document_id, parsed, parents, children, active)
        embeddings = self._embedding_function([r["retrieval_text"] for r in children])
        if len(embeddings) != len(result.children):
            raise RuntimeError("Embedding 返回结果数量与子块数量不一致")
        for record, embedding in zip(records[len(result.parents):], embeddings):
            record["embedding"] = embedding
            record["embedding_model"] = self.EMBEDDING_MODEL
        return records

    def reembed_stale_chunks(self):
        """为旧模型或维度不一致的子块重算向量，保留原切片和上下文。"""
        with self._upload_lock:
            return self._reembed_stale_chunks()

    def _reembed_stale_chunks(self):
        rows = self.db.chunks_needing_embedding(self.EMBEDDING_MODEL, self.EMBEDDING_DIMENSION)
        if not rows:
            return 0
        logger.info("发现 %s 个子块需要使用 %s 重新计算向量", len(rows), self.EMBEDDING_MODEL)
        updates = []
        batch_size = self._embedding_function.batch_size
        for start in range(0, len(rows), batch_size):
            batch = rows[start:start + batch_size]
            texts = [
                row["retrieval_text"]
                or "\n".join([*(row["heading_path"] or []), row["content"]])
                for row in batch
            ]
            vectors = self._embedding_function(texts)
            updates.extend(
                (row["chunk_id"], vector_literal(vector))
                for row, vector in zip(batch, vectors)
            )
        self.db.update_chunk_embeddings(self.EMBEDDING_MODEL, updates)
        logger.info("已重新计算 %s 个子块向量", len(updates))
        return len(updates)

    def preview_chunks(self, parsed, parent_size=1500, child_size=400, child_overlap=60, parent_max_tokens=1024):
        result = self.make_chunker(parent_size, child_size, child_overlap, parent_max_tokens).split(parsed)
        def details(piece):
            return {**piece.model_dump(), "char_count": len(piece.content),
                    "protected_matches": self.terminology.matches(piece.content),
                    "bm25_tokens": self.terminology.tokenize(piece.embedding_text),
                    "embedding_token_count": self.token_count(piece.embedding_text) if piece.chunk_type == "child" else None}
        return {"chunking_version": CHUNKING_VERSION,
                "parent_strategy": "Docling HybridChunker", "docling_input_source": parsed.docling_input_source,
                "config": {"parent_size": parent_size, "child_size": child_size,
                           "child_overlap": child_overlap, "embedding_max_tokens": 256, "context_reserve": self.contextualizer.reserve,
                           "parent_max_tokens": parent_max_tokens, "merge_peers": True},
                "parent_count": len(result.parents), "child_count": len(result.children),
                "parents": [details(piece) for piece in result.parents],
                "children": [details(piece) for piece in result.children]}

    def parsed_document(self, document_id):
        document = self.db.get_document(document_id)
        if document["parsed_content"]:
            parsed = ParsedDocument.model_validate(document["parsed_content"])
        elif document["content"]:
            parsed = self.document_loader.from_text(document["title"], document["content"], document["file_type"])
        else:
            raise ValueError("该历史文档缺少完整解析结果，请重新上传原文件")
        return document, parsed

    def preview_document(self, document_id):
        _, parsed = self.parsed_document(document_id)
        return {"document_id": document_id, **self.preview_chunks(parsed)}

    def reindex_document(self, document_id, contextual=True):
        # 先准备新结果。失败时旧片段仍可检索，提交后再刷新 BM25。
        with self._upload_lock:
            document, parsed = self.parsed_document(document_id)
            records = self._chunk_records(document_id, parsed, contextual)
            kb_id = document["knowledge_base_id"]
            with self._lock:
                with self.db.connect() as conn:
                    conn.execute("SELECT id FROM documents WHERE id = %s FOR UPDATE", (document_id,))
                    conn.execute("DELETE FROM chunks WHERE document_id = %s", (document_id,))
                    self.db.finish_upload(conn, kb_id, document_id, records,
                                          chunking_version=CHUNKING_VERSION, parsed=parsed)
                self._bm25_indexes.pop(kb_id, None)
                self._rebuild_bm25_index(kb_id)
            return {"document_id": document_id, "status": "completed", "contextualization": summary(records), "chunking_version": CHUNKING_VERSION,
                    "parent_chunks": sum(r["chunk_type"] == "parent" for r in records),
                    "child_chunks": sum(r["chunk_type"] == "child" for r in records),
                    "message": "已根据保存的解析结果重建父子块，片段 ID 可能发生变化"}

    def upload_document(self, filename: str, content: bytes, kb_id: UUID = DEFAULT_KB_ID, report=None):
        """持久化原文件，解析、切片、构建向量，并记录整个处理过程。"""
        digest = hashlib.sha256(content).hexdigest()
        file_id = uuid5(kb_id, json.dumps([filename, digest], ensure_ascii=False))
        suffix = Path(filename).suffix.lower()
        with self._upload_lock:
            duplicate = self.db.find_duplicate(kb_id, filename, digest)
            if duplicate:
                return 0, [duplicate["id"]]
            with self.db.connect() as conn:
                old = conn.execute("SELECT status, content_hash FROM documents WHERE id = %s", (file_id,)).fetchone()
            if old and old["status"] == "completed":
                file_id = uuid4()
            target = self.upload_dir / str(kb_id) / (str(file_id) + suffix)
            with self.db.connect() as conn:
                self.db.require_knowledge_base(conn, kb_id)

            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_suffix(target.suffix + ".tmp")
            temporary.write_bytes(content)
            temporary.replace(target)
            started = self.db.start_upload(kb_id, file_id, filename, suffix[1:], target, Path(filename).stem, digest)
            if not started:
                with self._lock:
                    self._bm25_indexes.pop(kb_id, None)
                    self._rebuild_bm25_index(kb_id)
                return 0, self.db.uploaded_document_ids(kb_id, target)

            document_ids = [file_id]
            try:
                self.db.update_document_status(file_id, "parsing")
                parsed_docs = self.document_loader.parse(filename, content)
                prepared = []
                for index, parsed in enumerate(parsed_docs):
                    document_id = file_id if index == 0 else uuid5(file_id, str(index))
                    if index:
                        self.db.start_upload(kb_id, document_id, filename, parsed.file_type, target, parsed.title, digest)
                        document_ids.append(document_id)
                    self.db.update_document_status(document_id, "indexing", parsed=parsed)
                    prepared.append((document_id, parsed))

                # 在事务中一次性保存本次上传的所有片段，成功后才更新 BM25。
                indexed = [(did, self._chunk_records(did, doc), doc) for did, doc in prepared]
                if report is not None:
                    report.update(summary([r for _, rows, _ in indexed for r in rows]))
                with self._lock:
                    with self.db.connect() as conn:
                        for document_id, records, parsed in indexed:
                            self.db.finish_upload(conn, kb_id, document_id, records,
                                          chunking_version=CHUNKING_VERSION, parsed=parsed)
                    self._bm25_indexes.pop(kb_id, None)
                    self._rebuild_bm25_index(kb_id)
                return sum(r["chunk_type"] == "child" for _, records, _ in indexed for r in records), document_ids
            except Exception as exc:
                logger.exception("文档处理失败: %s", file_id)
                for document_id in document_ids:
                    row = self.db.get_document(document_id)
                    if row["status"] != "completed":
                        self.db.update_document_status(document_id, "failed", error=str(exc)[:1500])
                raise

    def update_document(self, document_id, *, text=None, filename=None, content=None, expected_version=None):
        with self._upload_lock:
            previous = self.db.get_document(document_id)
            if previous["status"] != "completed":
                raise DocumentConflict("文档尚未完成入库，请先完成或重新上传")
            if expected_version is not None and expected_version != previous["version"]:
                raise DocumentConflict("expected_version 与当前版本不一致，请重新读取")
            raw = text["content"].encode("utf8") if text is not None else content
            digest = hashlib.sha256(raw).hexdigest()
            # 同类型相同内容跳过。修改标题的文本更新仍需重建标题相关索引。
            same = previous["content_hash"] == digest
            if same and (text is None or text["title"] == previous["title"]):
                return {"document_id": document_id, "updated": False, "reason": "unchanged",
                        "version": previous["version"], "content_hash": digest}
            if text is not None:
                parsed = self.document_loader.from_text(text["title"], text["content"])
                filename, file_type = text["title"], "text"
            else:
                parsed_docs = self.document_loader.parse(filename, raw)
                if len(parsed_docs) != 1:
                    raise ValueError("单文档更新只接受解析成一篇文档的文件，JSON 请只保留一个对象")
                parsed = parsed_docs[0]
                file_type = Path(filename).suffix.lower()[1:]
            records = self._chunk_records(document_id, parsed)
            target = None
            committed = False
            try:
                if text is None:
                    # 每次尝试使用独立文件路径，更新失败或并发时不会覆盖旧文件。
                    target = self.upload_dir / str(previous["knowledge_base_id"]) / str(document_id) / (
                        str(previous["version"] + 1) + "-" + uuid4().hex + Path(filename).suffix.lower())
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(raw)
                with self._lock:
                    others = [row for row in self.db.retrieval_rows(previous["knowledge_base_id"])
                              if row["document_id"] != document_id]
                    fields = ("chunk_id", "parent_id", "chunk_type", "content", "context_text", "retrieval_text",
                              "retrieval_mode", "context_status", "fallback_reason", "context_metadata",
                              "chunk_index", "page_number", "legacy_chunk_id", "heading_path", "page_numbers",
                              "protected_terms")
                    fresh = [{**{key: r.get(key) for key in fields},
                              "document_id": document_id, "knowledge_base_id": previous["knowledge_base_id"],
                              "title": parsed.title} for r in records if r["chunk_type"] == "child"]
                    bm25 = self._build_bm25_index(others + fresh)
                    with self.db.connect() as conn:
                        self.db.replace_document(conn, previous, parsed, records, filename, file_type, target,
                                                 digest, CHUNKING_VERSION)
                    committed = True
                    self._bm25_indexes[previous["knowledge_base_id"]] = bm25
            finally:
                if target is not None and not committed:
                    target.unlink(missing_ok=True)
            return {"document_id": document_id, "updated": True, "version": previous["version"] + 1,
                    "previous_version": previous["version"], "content_hash": digest,
                    "parent_chunks": sum(r["chunk_type"] == "parent" for r in records),
                    "child_chunks": sum(r["chunk_type"] == "child" for r in records),
                    "contextualization": summary(records)}

    def _cleanup_deleted_files(self, document):
        root = self.upload_dir.resolve()
        folder = root / str(document["knowledge_base_id"])
        candidates = set()
        report = {"removed": 0, "shared": 0, "failed": 0, "outside_uploads": 0}
        try:
            if document["file_path"]:
                candidates.add(Path(document["file_path"]))
            candidates.update(folder.glob(str(document["id"]) + ".*"))
            versions = folder / str(document["id"])
            if versions.resolve().is_relative_to(root) and versions.is_dir():
                candidates.update(path for path in versions.rglob("*") if path.is_file())
        except OSError:
            report["failed"] += 1
        for path in candidates:
            try:
                resolved = path.resolve()
                if not resolved.is_relative_to(root):
                    report["outside_uploads"] += 1
                    continue
                if self.db.file_is_referenced(path):
                    report["shared"] += 1
                    continue
                if path.is_file():
                    path.unlink()
                    report["removed"] += 1
            except Exception:
                # 数据库已提交，文件清理失败不能回滚成“删除失败”。
                report["failed"] += 1
                logger.warning("已删除文档 %s 的源文件清理失败", document["id"])
        return report

    def delete_document(self, document_id, expected_version=None):
        with self._upload_lock:
            previous = self.db.get_document(document_id)
            if previous["status"] in ("pending", "parsing", "indexing"):
                raise DocumentConflict("文档正在处理，请完成后再删除")
            if expected_version is not None and expected_version != previous["version"]:
                raise DocumentConflict("文档版本已变化，请刷新后再删除")
            kb_id = previous["knowledge_base_id"]
            with self._lock:
                remaining = [r for r in self.db.retrieval_rows(kb_id) if r["document_id"] != document_id]
                index = self._build_bm25_index(remaining)
                with self.db.connect() as conn:
                    counts = self.db.delete_document(conn, previous)
                self._bm25_indexes[kb_id] = index
            cleanup = self._cleanup_deleted_files(previous)
            return {"document_id": document_id, "knowledge_base_id": kb_id, "deleted": True,
                    **counts, "file_cleanup": cleanup}

    def _cleanup_deleted_base_files(self, kb_id, documents):
        root = self.upload_dir.resolve()
        folder = root / str(kb_id)
        paths = {Path(d["file_path"]) for d in documents if d["file_path"]}
        report = {"removed": 0, "shared": 0, "failed": 0, "outside_uploads": 0}
        scan_folder = False
        try:
            scan_folder = folder.resolve() == folder and folder != root and not folder.is_symlink()
            if scan_folder and folder.is_dir():
                paths.update(p for p in folder.rglob("*") if p.is_file())
            elif folder.exists():
                report["outside_uploads"] += 1
        except OSError:
            report["failed"] += 1
        for path in paths:
            try:
                if not path.resolve().is_relative_to(root):
                    report["outside_uploads"] += 1
                elif self.db.file_is_referenced(path):
                    report["shared"] += 1
                elif path.is_file():
                    path.unlink()
                    report["removed"] += 1
            except Exception:
                report["failed"] += 1
                logger.warning("已删除知识库 %s 的文件清理失败", kb_id)
        if scan_folder and folder.is_dir():
            try:
                directories = sorted([p for p in folder.rglob("*") if p.is_dir()],
                                     key=lambda p: len(p.parts), reverse=True) + [folder]
                for directory in directories:
                    if (not directory.is_symlink() and directory.resolve().is_relative_to(folder)
                            and not any(directory.iterdir())):
                        directory.rmdir()
            except OSError:
                report["failed"] += 1
        return report

    def delete_knowledge_base(self, kb_id, expected_updated_at=None):
        with self._upload_lock:
            with self._lock:
                with self.db.connect() as conn:
                    documents, counts = self.db.delete_knowledge_base(conn, kb_id, expected_updated_at)
                self._bm25_indexes.pop(kb_id, None)
            cleanup = self._cleanup_deleted_base_files(kb_id, documents)
            return {"knowledge_base_id": kb_id, "deleted": True, **counts, "file_cleanup": cleanup}

    def create_knowledge_base(self, name, description):
        with self._lock:
            row = self.db.create_knowledge_base(uuid4(), name, description)
            self._bm25_indexes[row["id"]] = (None, [], [])
            return row

    def search(self, query: str, top_k: int = 5, kb_id: UUID = DEFAULT_KB_ID):
        with self._lock:
            if self.db.count(kb_id) == 0:
                return {"vector_results": [], "bm25_results": []}
            return {
                "vector_results": self._vector_search(query, top_k, kb_id),
                "bm25_results": self._bm25_search(query, top_k, kb_id),
            }

    def _vector_search(self, query, top_k, kb_id):
        embedding = self._embedding_function([query])[0]
        return self.db.vector_search(kb_id, embedding, self.EMBEDDING_MODEL, top_k)

    def _bm25_search(self, query, top_k, kb_id):
        query_tokens = self._tokenize(query)
        if kb_id not in self._bm25_indexes:
            self._rebuild_bm25_index(kb_id)
        bm25, rows, tokenized_documents = self._bm25_indexes[kb_id]
        if not query_tokens or bm25 is None:
            return []
        scores = bm25.get_scores(query_tokens)
        query_set = set(query_tokens)
        ranked_indices = sorted(range(len(scores)), key=lambda idx: float(scores[idx]), reverse=True)
        items = []
        for idx in ranked_indices:
            if not query_set.intersection(tokenized_documents[idx]):
                continue
            items.append({
                **rows[idx],
                "rank": len(items) + 1,
                "score": round(float(scores[idx]), 4),
            })
            if len(items) >= top_k:
                break
        return items

    def _build_bm25_index(self, source_rows):
        rows, tokens = [], []
        for row in source_rows:
            terms = self._tokenize(row.get("retrieval_text") or "\n".join([*row["heading_path"], row["content"]]))
            if terms:
                rows.append(row)
                tokens.append(terms)
        return BM25Okapi(tokens) if tokens else None, rows, tokens

    def _rebuild_bm25_index(self, kb_id):
        self._bm25_indexes[kb_id] = self._build_bm25_index(self.db.retrieval_rows(kb_id))

    async def search_async(self, query: str, top_k: int = 5, kb_id: UUID = DEFAULT_KB_ID):
        return await asyncio.to_thread(self.search, query, top_k, kb_id)

    async def doc_count_async(self, kb_id: UUID = DEFAULT_KB_ID):
        return await asyncio.to_thread(self.db.count, kb_id)

    def _tokenize(self, text: str) -> List[str]:
        return self.terminology.tokenize(text)

    @staticmethod
    def _default_documents() -> list[dict[str, str]]:
        """导入默认知识库文档（客服场景常见问题）。"""
        default_docs = [
            {
                "title": "退款政策",
                "content": (
                    "退款政策说明。"
                    "用户在购买后 7 天内可以申请无理由退款。"
                    "退款申请提交后，系统会在 1-3 个工作日内审核。"
                    "审核通过后，款项将在 5-7 个工作日内退回原支付账户。"
                    "如果商品已发货，需要先完成退货流程才能退款。"
                    "退货运费由用户承担，除非是商品质量问题。"
                    "超过 7 天但未超过 30 天的订单，需要提供商品质量问题的证据才能退款。"
                ),
            },
            {
                "title": "订单查询",
                "content": (
                    "订单查询指南。"
                    "用户可以通过订单号查询订单状态。"
                    "订单状态包括：待支付、已支付、已发货、运输中、已签收、已完成。"
                    "如果订单显示已发货但超过 7 天未收到，可以联系客服申请查件。"
                    "物流信息通常在发货后 24 小时内更新。"
                    "如果订单显示异常，请提供订单号联系客服处理。"
                ),
            },
            {
                "title": "账户安全",
                "content": (
                    "账户安全说明。"
                    "建议用户定期修改密码，密码长度至少 8 位，包含字母和数字。"
                    "如果忘记密码，可以通过绑定的手机号或邮箱重置。"
                    "发现账户异常登录时，系统会自动锁定账户并发送通知。"
                    "用户可以在安全设置中开启两步验证，提高账户安全性。"
                    "不要将密码分享给他人，客服人员不会索要用户密码。"
                ),
            },
            {
                "title": "技术故障排查",
                "content": (
                    "常见技术问题排查。"
                    "应用崩溃：请尝试清除缓存后重启应用，如果问题持续请更新到最新版本。"
                    "登录失败 401 错误：表示认证失败，请检查用户名密码是否正确，或尝试重置密码。"
                    "页面加载慢：检查网络连接，尝试切换 WiFi 或移动数据。"
                    "支付失败：确认银行卡余额充足，检查是否开启了网上支付功能。"
                    "500 服务器错误：这是服务端问题，请稍后重试，如果持续出现请联系技术支持。"
                ),
            },
            {
                "title": "会员与积分",
                "content": (
                    "会员积分规则。"
                    "每消费 1 元累积 1 积分。"
                    "积分可以在下次购物时抵扣，100 积分 = 1 元。"
                    "会员等级分为：普通会员、银卡会员（累计消费 1000 元）、金卡会员（累计消费 5000 元）。"
                    "银卡会员享受 95 折优惠，金卡会员享受 9 折优惠。"
                    "积分有效期为 1 年，过期自动清零。"
                    "生日当月消费可获得双倍积分。"
                ),
            },
            {
                "title": "配送说明",
                "content": (
                    "配送服务说明。"
                    "标准配送：3-5 个工作日送达，免运费（订单满 99 元）。"
                    "加急配送：1-2 个工作日送达，运费 15 元。"
                    "同城配送：当日达或次日达，运费 10 元。"
                    "偏远地区可能需要额外 2-3 天。"
                    "配送时间为每天 9:00-18:00，节假日可能延迟。"
                    "如果需要修改收货地址，请在发货前联系客服。"
                ),
            },
        ]
        return default_docs
