"""Tenant administration and document sharing for dual-store JWT deployments."""
import asyncio
import os
from typing import Literal
from uuid import UUID, uuid4

import pymysql
import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from api.access import authorize
from api.workspace import ACTIONS, audit
from knowledge import progress
from knowledge.mysql_database import transaction
from knowledge.tenancy import (check_target, current, document_access, enabled, identity, record,
                                unchanged, verify_reader)

router = APIRouter(prefix="/access", tags=["企业与文档授权"])


def verify_mode():
    dual = os.getenv("KNOWLEDGE_DB_MODE") == "dual"
    if enabled() and (not dual or os.getenv("KNOWLEDGE_AUTH_MODE") != "jwt"):
        raise RuntimeError("企业隔离必须同时启用双库和登录")
    if dual:
        with transaction() as tx:
            marker = tx.one("SELECT setting_value FROM catalog_settings WHERE setting_key='tenancy'")
        if bool(marker) != enabled() or (marker and marker["setting_value"] != "on"):
            raise RuntimeError("租户迁移状态与运行配置不符，已拒绝启动")
    if enabled():
        verify_reader(os.environ["DATABASE_URL"])


def prepare(request):
    scope = identity(request.state.user)
    token = current.set(scope)
    try:
        path = request.path_params
        kb = path.get("knowledge_base_id")
        if request.scope["endpoint"].__name__ in {"search","upload_knowledge","add_knowledge","knowledge_stats"}:
            kb = request.query_params.get("knowledge_base_id",scope.default)
            if not kb:
                raise KeyError("请先创建本企业的知识库")
            request.state.resolved_kb = UUID(str(kb))
        def parse(value):
            return UUID(str(value)) if value is not None else None
        check_target(parse(kb),parse(path.get("document_id")),parse(path.get("chunk_id")),
                     request.method in {"PUT","DELETE","POST"})
        return scope
    finally:
        current.reset(token)


async def bind(request: Request, auth=Depends(authorize)):
    if request.scope["route"].path.startswith("/access/") and not enabled():
        raise HTTPException(404,"未启用企业隔离")
    if not enabled() or not hasattr(request.state,"user"):
        yield
        return
    try:
        scope = await asyncio.to_thread(prepare,request)
    except KeyError:
        raise HTTPException(404,"资源不存在或不可访问") from None
    except ValueError:
        raise HTTPException(422,"资源标识格式错误") from None
    request.state.scope_info = scope
    token = current.set(scope)
    tracking = None
    try:
        if request.scope["endpoint"].__name__ == "upload_knowledge":
            tracking = progress.begin(scope, request.headers.get("X-Upload-ID", ""))
        yield
    finally:
        progress.finish(tracking)
        current.reset(token)


async def guard_response(request: Request, call_next):
    try:
        result = await call_next(request)
        scope = getattr(request.state,"scope_info",None)
        if scope:
            name = request.scope["endpoint"].__name__
            if name in ACTIONS:
                path = request.path_params
                resource = (path.get("document_id") or path.get("knowledge_base_id") or
                            path.get("user_id") or getattr(request.state, "resolved_kb", None))
                await asyncio.to_thread(audit, scope, name, resource, result.status_code,
                                        getattr(request.state, "audit_label", ""))
            if result.status_code < 300 and (request.method=="GET" or name=="search"):
                if not await asyncio.to_thread(unchanged,scope,request.state.jti):
                    return JSONResponse({"detail":"授权已变化，请重新获取"},status_code=409)
            result.headers["Cache-Control"] = "no-store"
        return result
    except (pymysql.MySQLError, psycopg.OperationalError):
        if not enabled():
            raise
        return JSONResponse({"detail":"数据服务不可用，无法确认访问权限"},status_code=503)


class Department(BaseModel):
    name: str = Field(min_length=1,max_length=100)


class Members(BaseModel):
    users: set[UUID] = Field(max_length=5000)
    version: int = Field(ge=1)


class Permission(BaseModel):
    visibility: Literal["private","company","selected"]
    users: set[UUID] = Field(default_factory=set,max_length=5000)
    departments: set[UUID] = Field(default_factory=set,max_length=5000)
    revision: int = Field(ge=1)


def directory(tx):
    scope = current.get()
    users = tx.all("SELECT id,username FROM auth_users WHERE tenant_id=%s ORDER BY username",(scope.tenant,))
    groups = tx.all("SELECT id,name FROM departments WHERE tenant_id=%s ORDER BY name",(scope.tenant,))
    return {"users":users,"departments":groups}


def validate(ids, rows):
    if not set(map(str,ids)).issubset({r["id"] for r in rows}):
        raise HTTPException(422,"授权对象不可用")


def lock_scope(tx):
    scope = current.get()
    row = tx.one("SELECT acl_version FROM tenants WHERE id=%s FOR UPDATE",(scope.tenant,))
    if not row or row["acl_version"] != scope.version:
        raise HTTPException(409,"授权已变化，请刷新重试")


@router.get("/directory")
def get_directory():
    scope = current.get()
    with transaction() as tx:
        data = directory(tx)
        data.update(tenant=scope.name,version=scope.version)
        for group in data["departments"]:
            group["users"] = [r["user_id"] for r in tx.all("""SELECT m.user_id FROM department_members m
                JOIN auth_users u ON m.user_id=u.id WHERE u.tenant_id=%s AND m.department_id=%s""",
                (scope.tenant,group["id"]))]
        return data


@router.post("/departments", status_code=201)
def create_department(body: Department):
    scope = current.get()
    name = body.name.strip()
    if not name:
        raise HTTPException(422,"部门名称不能为空")
    with transaction() as tx:
        lock_scope(tx)
        did = str(uuid4())
        try:
            tx.execute("INSERT INTO departments(id,tenant_id,name) VALUES (%s,%s,%s)",(did,scope.tenant,name))
        except pymysql.err.IntegrityError:
            raise HTTPException(409,"部门名称已存在") from None
        record(tx,did,"create_department",{"name":name})
        return {"id":did,"name":name}


@router.put("/departments/{dept_id}/members")
def set_members(dept_id: UUID, body: Members):
    scope = current.get()
    with transaction() as tx:
        lock_scope(tx)
        if body.version != scope.version:
            raise HTTPException(409,"部门信息已变化，请刷新")
        data = directory(tx)
        validate([dept_id],data["departments"])
        validate(body.users,data["users"])
        tx.execute("DELETE FROM department_members WHERE department_id=%s",(str(dept_id),))
        for user in body.users:
            tx.execute("INSERT INTO department_members VALUES (%s,%s)",(str(dept_id),str(user)))
        record(tx,dept_id,"set_members",body.model_dump(mode="json"))
    return {"ok":True}


@router.get("/documents/{document_id}")
def get_policy(document_id: UUID):
    with transaction() as tx:
        try:
            document_access(tx,document_id,True)
        except KeyError:
            raise HTTPException(404,"文档不存在或无权管理") from None
        data = directory(tx)
        row = tx.one("SELECT visibility,revision FROM document_policy WHERE document_id=%s",(document_id,))
        if not row:
            raise HTTPException(404,"授权信息不存在")
        grants = tx.all("SELECT * FROM document_grants WHERE document_id=%s",(document_id,))
        return {**data,**row,"selected_users":[g["subject_id"] for g in grants if g["subject_type"]=="user"],
                "selected_departments":[g["subject_id"] for g in grants if g["subject_type"]=="department"]}


@router.put("/documents/{document_id}")
def set_policy(document_id: UUID, body: Permission):
    if (body.visibility=="selected") != bool(body.users or body.departments):
        raise HTTPException(422,"仅指定授权模式可选择用户或部门，且至少选择一项")
    with transaction() as tx:
        lock_scope(tx)
        data = directory(tx)
        validate(body.users,data["users"])
        validate(body.departments,data["departments"])
        try:
            document_access(tx,document_id,True)
        except KeyError:
            raise HTTPException(404,"文档不存在或无权管理") from None
        if not tx.execute("""UPDATE document_policy SET visibility=%s,revision=revision+1
            WHERE document_id=%s AND revision=%s""",(body.visibility,document_id,body.revision)).rowcount:
            raise HTTPException(409,"权限已变化，请重新打开")
        tx.execute("DELETE FROM document_grants WHERE document_id=%s",(document_id,))
        for kind,ids in (("user",body.users),("department",body.departments)):
            for uid in ids:
                tx.execute("INSERT INTO document_grants VALUES (%s,%s,%s)",(document_id,kind,str(uid)))
        record(tx,document_id,"set_access",body.model_dump(mode="json"))
    return {"revision":body.revision+1}


@router.get("/logs")
def permission_history():
    with transaction() as tx:
        return tx.all("""SELECT actor_id,resource_id,action_name,changes,created_at FROM permission_logs
                         WHERE tenant_id=%s AND LEFT(action_name,3)!='op:' ORDER BY id DESC LIMIT 100""",(current.get().tenant,))
