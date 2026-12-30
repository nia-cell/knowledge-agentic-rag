"""第一组知识库服务的 FastAPI 入口。"""
import asyncio
import os
from datetime import datetime
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID
from typing import Literal

from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field
from psycopg.errors import UniqueViolation

from ingestion.document_loader import DocumentParseError, SUPPORTED_SUFFIXES
from ingestion.models import DocumentBlock, ParsedDocument
from api.workspace import router as workspace_router
from api.access import router as access_router
from api.permissions import bind, guard_response, router as permission_router, verify_mode
from knowledge.tenancy import enabled
from knowledge.accounts import store
from knowledge.database import DEFAULT_KB_ID, DocumentConflict
from knowledge.knowledge_base import KnowledgeBase
from knowledge.embedding import EmbeddingError


DEFAULT_DATA_PATH = Path(__file__).resolve().parents[1] / "data" / "chroma"
MAX_UPLOAD_SIZE = 10 * 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI):
    path = os.getenv("CHROMA_PERSIST_DIRECTORY", str(DEFAULT_DATA_PATH))
    database_url = os.getenv(
        "DATABASE_URL", "postgresql://knowledge:knowledge_dev@localhost:5433/knowledge"
    )
    app.state.knowledge_base = await asyncio.to_thread(KnowledgeBase, database_url, path)
    app.state.accounts = await asyncio.to_thread(store, app.state.knowledge_base.db)
    await asyncio.to_thread(verify_mode)
    yield


app = FastAPI(title="Knowledge 知识库服务", version="0.2.0", lifespan=lifespan,
              dependencies=[Depends(bind)])
app.include_router(access_router)
app.include_router(permission_router)
app.include_router(workspace_router)
app.middleware("http")(guard_response)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    if request.scope["route"].path.startswith("/auth/"):
        return JSONResponse(status_code=422, content={"detail": "请检查账号、密码长度及角色设置"})
    return await request_validation_exception_handler(request, exc)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5175", "http://127.0.0.1:5175"],
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "Authorization", "X-Upload-ID"],
)


class DocInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: str = Field(min_length=1)
    content: str = Field(min_length=1)


class BatchDocInput(BaseModel):
    documents: list[DocInput] = Field(min_length=1)


class KnowledgeBaseInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    description: str = ""


class ChunkPreviewInput(BaseModel):
    title: str = "分块预览"
    content: str = Field(default="", description="可包含 #、## 等 Markdown 标题。与 blocks 至少提供一种。")
    blocks: list[DocumentBlock] | None = Field(default=None, description="可直接复制文档详情 parsed_content.blocks，保留类型、标题层级及页码。")
    parent_size: int = Field(default=1500, ge=40, le=10000, description="Docling 父块输出的项目层字符上限")
    parent_max_tokens: int = Field(default=1024, ge=32, le=8192, description="Docling HybridChunker 的原生父块 token 预算")
    child_size: int = Field(default=400, ge=20, le=2000)
    child_overlap: int = Field(default=60, ge=0, le=1000)


@app.post("/knowledge/chunking/preview", tags=["分块"])
async def preview_chunks(body: ChunkPreviewInput, request: Request):
    """预览父子块、专业词匹配位置、BM25 词项和真实 Embedding token 数。此次预览只计算，不入库。"""
    kb = request.app.state.knowledge_base
    if not body.blocks and not body.content.strip():
        raise HTTPException(422, "请提供非空 content 或 blocks")
    if body.blocks:
        parsed = ParsedDocument(title=body.title, content=body.content or "\n".join(b.content for b in body.blocks),
                                file_type="preview", blocks=body.blocks)
    else:
        parsed = await run_db(kb.document_loader.from_text, body.title, body.content)
    return await run_db(kb.preview_chunks, parsed, body.parent_size, body.child_size, body.child_overlap, body.parent_max_tokens)


async def run_db(func, *args):
    try:
        return await asyncio.to_thread(func, *args)
    except EmbeddingError as exc:
        raise HTTPException(502, "向量服务请求失败，请检查模型服务后重试，内容更新时旧版本保留") from exc
    except DocumentConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, exc.args[0]) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/health", tags=["服务状态"])
async def health(request: Request):
    count = 0 if enabled() else await run_db(request.app.state.knowledge_base.db.total_child_count)
    return {"status": "ok", "total_chunks": count}


@app.get("/knowledge/bases", tags=["知识库"])
async def list_knowledge_bases(request: Request):
    return await run_db(request.app.state.knowledge_base.db.list_knowledge_bases)


@app.post("/knowledge/bases", tags=["知识库"], status_code=201)
async def create_knowledge_base(body: KnowledgeBaseInput, request: Request):
    request.state.audit_label = body.name
    try:
        return await run_db(request.app.state.knowledge_base.create_knowledge_base, body.name, body.description)
    except UniqueViolation as exc:
        raise HTTPException(409, "知识库名称已存在") from exc


@app.put("/knowledge/bases/{knowledge_base_id}", tags=["知识库"])
async def update_knowledge_base(knowledge_base_id: UUID, body: KnowledgeBaseInput, request: Request,
                                expected_updated_at: datetime = Query(...)):
    """仅更新名称和描述。提交知识库列表中的 updated_at，防止覆盖他人的修改。"""
    try:
        return await run_db(request.app.state.knowledge_base.db.update_knowledge_base,
                            knowledge_base_id, body.name, body.description, expected_updated_at)
    except UniqueViolation as exc:
        raise HTTPException(409, "知识库名称已存在") from exc


@app.get("/knowledge/bases/{knowledge_base_id}/documents", tags=["文档"])
async def list_documents(request: Request, knowledge_base_id: UUID):
    return await run_db(request.app.state.knowledge_base.db.list_documents, knowledge_base_id)


@app.get("/knowledge/documents/{document_id}/chunks", tags=["分块"])
async def list_chunks(request: Request, document_id: UUID,
                      chunk_type: Literal["parent", "child"] | None = None, parent_id: UUID | None = None):
    """按类型查看父/子块，或指定 parent_id 查看某个父块的全部子块。"""
    return await run_db(request.app.state.knowledge_base.db.list_chunks, document_id, chunk_type, parent_id)


@app.post("/knowledge/documents/{document_id}/reindex", tags=["分块"])
async def reindex_document(request: Request, document_id: UUID,
                           contextual: bool = Query(True, description="启用 DeepSeek 背景增强，关闭则按标题路径和原文建索引")):
    """使用已保存的解析结果重建单篇文档父子块。事务替换旧片段，旧 chunk_id 可能变化。"""
    return await run_db(request.app.state.knowledge_base.reindex_document, document_id, contextual)


@app.get("/knowledge/documents/{document_id}/chunking-preview", tags=["分块"])
async def preview_document(request: Request, document_id: UUID):
    """读取已保存的 Docling 原生结构（旧记录适配 blocks），预览父子块及专业词保护结果。只计算，不替换已存片段。"""
    return await run_db(request.app.state.knowledge_base.preview_document, document_id)


@app.get("/knowledge/chunks/{chunk_id}", tags=["分块"])
async def get_chunk(request: Request, chunk_id: UUID):
    return await run_db(request.app.state.knowledge_base.db.get_chunk, chunk_id)


@app.get("/knowledge/stats", tags=["知识库"])
async def knowledge_stats(request: Request, knowledge_base_id: UUID = DEFAULT_KB_ID):
    kb = request.app.state.knowledge_base
    knowledge_base_id = getattr(request.state,"resolved_kb",knowledge_base_id)
    count = await run_db(kb.db.count, knowledge_base_id)
    counts = await run_db(kb.db.chunk_counts, knowledge_base_id)
    return {"total_chunks": count, "knowledge_base_id": knowledge_base_id, **counts}


async def import_documents(request: Request, documents: list[DocInput], knowledge_base_id: UUID,
                           filename: str | None = None, file_type: str = "text"):
    kb = request.app.state.knowledge_base
    records = [
        {**doc.model_dump(), "filename": filename or doc.title, "file_type": file_type}
        for doc in documents
    ]
    report = {}
    request.state.audit_label = records[0]["title"] if records else ""
    added = await run_db(kb.add_documents, records, knowledge_base_id, report)
    return {
        **report,
        "message": f"成功新增 {added} 个文档片段",
        "added_chunks": added,
        "total_chunks": await kb.doc_count_async(knowledge_base_id),
        "knowledge_base_id": knowledge_base_id,
    }


@app.post("/knowledge/add", tags=["知识库"])
async def add_knowledge(body: BatchDocInput, request: Request, knowledge_base_id: UUID = DEFAULT_KB_ID):
    """导入文本，使用标题层级父块、递归子块及专业词保护。支持 Markdown 标题。"""
    return await import_documents(request, body.documents, getattr(request.state,"resolved_kb",knowledge_base_id))


@app.get("/knowledge/documents/{document_id}", tags=["文档"])
async def get_document(request: Request, document_id: UUID):
    """查看文档解析状态、原始文件路径、Markdown 和结构化解析结果。"""
    return await run_db(request.app.state.knowledge_base.db.get_document, document_id)


@app.post("/knowledge/upload", tags=["知识库"])
async def upload_knowledge(request: Request, file: UploadFile = File(...),
                           knowledge_base_id: UUID = DEFAULT_KB_ID):
    """支持 PDF（包含扫描件）、DOCX、PPTX、XLSX、Markdown、HTML、TXT 和 JSON。"""
    knowledge_base_id = getattr(request.state,"resolved_kb",knowledge_base_id)
    try:
        filename = Path((file.filename or "unknown").replace(chr(92), "/")).name
        request.state.audit_label = filename
        suffix = Path(filename).suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            raise HTTPException(400, "不支持的文件格式")
        content = await file.read(MAX_UPLOAD_SIZE + 1)
        if len(content) > MAX_UPLOAD_SIZE:
            raise HTTPException(413, "文件大小超过 10 MiB")
        kb = request.app.state.knowledge_base
        try:
            report = {}
            added, document_ids = await run_db(kb.upload_document, filename, content, knowledge_base_id, report)
        except DocumentParseError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {
            "message": f"成功新增 {added} 个文档片段",
            "added_chunks": added,
            "total_chunks": await kb.doc_count_async(knowledge_base_id),
            "knowledge_base_id": knowledge_base_id,
            "document_ids": document_ids,
            "contextualization": report or {"skipped": "duplicate"},
            "filename": filename,
            "status": "completed",
        }
    finally:
        await file.close()


@app.post("/search", tags=["检索"])
async def search(
    request: Request,
    query: str = Query(min_length=1),
    top_k: int = Query(default=5, ge=1, le=100),
    knowledge_base_id: UUID = DEFAULT_KB_ID,
):
    """在指定知识库内独立返回向量召回和 BM25 召回，每路最多 top_k 条。"""
    knowledge_base_id = getattr(request.state,"resolved_kb",knowledge_base_id)
    query = query.strip()
    if not query:
        raise HTTPException(422, "query 不能为空")
    result = await run_db(request.app.state.knowledge_base.search, query, top_k, knowledge_base_id)
    return {"query": query, "knowledge_base_id": knowledge_base_id, **result}


@app.get("/knowledge/embedding", tags=["检索"])
async def embedding_status(request: Request):
    """查看当前文本嵌入模型设置，不返回密钥。"""
    kb = request.app.state.knowledge_base
    return {"model": kb.EMBEDDING_MODEL, "dimension": kb.EMBEDDING_DIMENSION,
            "api_key_configured": bool(kb._embedding_function.api_key)}


@app.post("/knowledge/reindex-embeddings", tags=["检索"])
async def reindex_embeddings(request: Request):
    """为旧模型或维度不一致的子块重算向量，保留原切片与上下文。"""
    kb = request.app.state.knowledge_base
    updated = await run_db(kb.reembed_stale_chunks)
    return {"updated_chunks": updated, "embedding_model": kb.EMBEDDING_MODEL,
            "embedding_dimension": kb.EMBEDDING_DIMENSION}


@app.get("/knowledge/contextualization", tags=["分块"])
async def contextualization(request: Request):
    """查看服务端增强设置，不调用模型，不返回密钥。"""
    ctx = request.app.state.knowledge_base.contextualizer
    return {"enabled": ctx.enabled, "api_key_configured": bool(ctx.key), "model": ctx.model,
            "reasoning_effort": ctx.reasoning_effort or None,
            "result_cache": ctx.cache, "prompt_version": ctx.version, "context_reserve": ctx.reserve,
            "base_max_tokens": 256 - ctx.reserve}


@app.put("/knowledge/documents/{document_id}/content", tags=["文档"])
async def update_document_content(document_id: UUID, body: DocInput, request: Request,
                                  expected_version: int | None = Query(None, ge=1)):
    """替换指定文档的标题和正文。内容及标题相同跳过，成功后版本号加一。"""
    from functools import partial
    return await run_db(partial(request.app.state.knowledge_base.update_document,
                               document_id, text=body.model_dump(), expected_version=expected_version))


@app.put("/knowledge/documents/{document_id}/file", tags=["文档"])
async def update_document_file(document_id: UUID, request: Request, file: UploadFile = File(...),
                               expected_version: int | None = Query(None, ge=1)):
    """上传已有文档的新版本，ID 不变。相同文件内容跳过，处理失败保留旧版。"""
    from functools import partial
    try:
        filename = Path((file.filename or "unknown").replace(chr(92), "/")).name
        if Path(filename).suffix.lower() not in SUPPORTED_SUFFIXES:
            raise HTTPException(400, "不支持的文件格式")
        raw = await file.read(MAX_UPLOAD_SIZE + 1)
        if len(raw) > MAX_UPLOAD_SIZE:
            raise HTTPException(413, "文件大小超过 10 MiB")
        return await run_db(partial(request.app.state.knowledge_base.update_document,
                                   document_id, filename=filename, content=raw, expected_version=expected_version))
    finally:
        await file.close()


@app.delete("/knowledge/documents/{document_id}", tags=["文档"])
async def delete_document(document_id: UUID, request: Request,
                          expected_version: int | None = Query(None, ge=1)):
    """永久删除指定文档、全部父子分块、向量及增强缓存，并刷新 BM25。"""
    return await run_db(request.app.state.knowledge_base.delete_document, document_id, expected_version)


@app.delete("/knowledge/bases/{knowledge_base_id}", tags=["知识库"])
async def delete_knowledge_base(knowledge_base_id: UUID, request: Request,
                                expected_updated_at: datetime | None = Query(None)):
    """永久删除知识库及其全部文档、父子分块、向量和增强缓存。"""
    return await run_db(request.app.state.knowledge_base.delete_knowledge_base,
                        knowledge_base_id, expected_updated_at)
