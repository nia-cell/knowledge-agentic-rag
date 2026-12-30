"""Read models for the authenticated enterprise workspace."""
import json
import logging
from uuid import UUID

from fastapi import APIRouter, Request

from knowledge import progress
from knowledge.mysql_database import transaction, dump, LIVE
from knowledge.tenancy import current, visibility

router = APIRouter(prefix="/access", tags=["工作空间"])
ACTIONS = {"upload_knowledge", "add_knowledge", "update_document_file", "update_document_content",
           "delete_document", "reindex_document", "create_knowledge_base", "update_knowledge_base",
           "delete_knowledge_base", "create_user", "update_user", "reindex_embeddings"}


def audit(scope, action, resource, status, label):
    # Keep the result of a committed write even if the auxiliary log is unavailable.
    try:
        with transaction() as tx:
            tx.execute("""INSERT INTO permission_logs(tenant_id,actor_id,resource_id,action_name,changes)
                VALUES (%s,%s,%s,%s,%s)""", (scope.tenant, scope.uid, str(resource or "")[:36],
                "op:" + action, dump({"status": status, "label": label[:180]})))
    except Exception:
        logging.getLogger(__name__).exception("Operation log unavailable")


@router.get("/activity")
def activity():
    with transaction() as tx:
        rows = tx.all("""SELECT l.id,l.action_name,l.resource_id,l.created_at,l.changes,u.username
            FROM permission_logs l LEFT JOIN auth_users u ON l.actor_id=u.id AND l.tenant_id=u.tenant_id
            WHERE l.tenant_id=%s ORDER BY l.id DESC LIMIT 200""", (current.get().tenant,))
    for row in rows:
        data = json.loads(row.pop("changes"))
        row.update(label=data.get("label") or data.get("name") or data.get("visibility"),
                   status=data.get("status", 200))
    return rows


@router.get("/progress/{job}")
def upload_progress(job: UUID):
    return {"stage": progress.read(current.get(), job)}


@router.get("/bases/{knowledge_base_id}/visibility")
def document_visibility(knowledge_base_id: UUID):
    scope = current.get()
    clause, params = visibility()
    with transaction() as tx:
        rows = tx.all(f"""SELECT d.id,p.visibility,p.owner_id FROM documents d JOIN document_policy p
            ON p.document_id=d.id WHERE d.knowledge_base_id=%s AND {clause}""", (knowledge_base_id,*params))
    return {str(r["id"]): {"visibility":r["visibility"], "manage":scope.admin or r["owner_id"] == scope.uid}
            for r in rows}


@router.get("/bases/{knowledge_base_id}/indexes")
def index_status(request: Request, knowledge_base_id: UUID):
    service = request.app.state.knowledge_base
    kb = knowledge_base_id
    engine = service.db.vectors
    with service._lock, service.db.snapshot(kb) as (pg, state):
        seq = state["version"]
        bm = service._bm25_indexes.get(kb)
        rows = pg.execute("""SELECT count(*) AS total,
            count(*) FILTER (WHERE vector_dims(embedding)=%s AND embedding_model=%s) AS vectors
            FROM kb_index.search_chunks WHERE knowledge_base_id=%s AND valid_from<=%s
            AND (valid_to IS NULL OR valid_to>%s)""",
            (service.EMBEDDING_DIMENSION, service.EMBEDDING_MODEL, kb, seq, seq)).fetchone()
        hnsw = pg.execute("""SELECT EXISTS (SELECT FROM pg_index i JOIN pg_class c
            ON i.indexrelid=c.oid JOIN pg_am a ON c.relam=a.oid
            WHERE i.indexrelid=to_regclass('kb_index.idx_chunks_hnsw_v4_1024')
            AND i.indrelid='kb_index.search_chunks'::regclass AND a.amname='hnsw'
            AND i.indisvalid AND i.indisready) AS ok""").fetchone()["ok"]
        with transaction() as tx:
            business = tx.one(f"""SELECT COUNT(*) AS n FROM {LIVE} WHERE d.knowledge_base_id=%s
                AND d.status='completed' AND c.chunk_type='child'""", (kb,))["n"]
            jobs = tx.all("""SELECT state,COUNT(*) AS n FROM index_outbox WHERE knowledge_base_id=%s
                AND state!='done' GROUP BY state""", (kb,))
        bm_count = len(bm.rows) if bm is not None else None
        bm_version = bm.version if bm is not None else None
        return {"published":seq, "business":business, **rows, "dimension":service.EMBEDDING_DIMENSION,
                "model":service.EMBEDDING_MODEL, "hnsw":hnsw, "ready":engine.ready and hnsw,
                "threshold":engine.config.threshold, "bm_version":bm_version, "bm_count":bm_count,
                "terms":len(bm.postings) if bm is not None else None, "jobs":jobs,
                "synced":not jobs and business == rows["total"] == rows["vectors"] == bm_count and bm_version == seq}

