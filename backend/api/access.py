"""Central policy applied to FastAPI endpoints, including both /search and ID lookups."""
from uuid import UUID
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from knowledge.accounts import InvalidLogin, Role, TooManyAttempts
from knowledge.database import DocumentConflict

router = APIRouter(prefix="/auth", tags=["登录与账号"])
bearer = HTTPBearer(auto_error=False)
PUBLIC = {"health", "auth_status", "login"}
POLICY = {
    "read": {"document_visibility", "me", "organization", "logout", "change_password", "list_knowledge_bases", "list_documents",
             "list_chunks", "get_chunk", "knowledge_stats", "get_document", "search",
             "preview_document", "contextualization", "embedding_status"},
    "write": {"upload_progress", "create_knowledge_base", "update_knowledge_base", "preview_chunks", "reindex_document",
              "add_knowledge", "upload_knowledge", "update_document_content",
              "update_document_file", "delete_document", "get_policy", "set_policy"},
    "delete_base": {"delete_knowledge_base"},
    "maintain": {"reindex_embeddings"},
    "accounts": {"index_status", "activity", "list_users", "create_user", "update_user", "get_directory", "create_department", "set_members", "permission_history"},
}


def unauthorized():
    return HTTPException(401, "需要重新登录", headers={"WWW-Authenticate": "Bearer"})


def authorize(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    name = request.scope["endpoint"].__name__
    accounts = request.app.state.accounts
    if accounts is None:
        if name != "auth_status" and request.scope["route"].path.startswith("/auth/"):
            raise HTTPException(404, "当前部署未开启登录")
        return
    if name in PUBLIC:
        return
    if not credentials:
        raise unauthorized()
    try:
        user, jti = accounts.identify(credentials.credentials)
    except InvalidLogin:
        raise unauthorized() from None
    if not any(name in POLICY[right] for right in user["permissions"]):
        raise HTTPException(403, "当前角色无权执行此操作")
    request.state.user, request.state.jti = user, jti


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("password", "new_password", check_fields=False)
    @classmethod
    def nonblank(cls, value):
        if value is not None and not value.get_secret_value().strip():
            raise ValueError("密码不能为空")
        return value


Username = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{3,64}$")]
Password = Annotated[SecretStr, Field(min_length=12, max_length=128)]


class Login(Form):
    username: Username
    password: Password


class NewUser(Login):
    role: Role = Role.employee


class Update(Form):
    role: Role
    enabled: bool
    revision: int = Field(ge=1)
    password: Password | None = None


class Change(Form):
    old_password: Password
    new_password: Password


def address(request):
    return request.client.host if request.client else "local"


def mutate(fn, *args):
    try:
        return fn(*args)
    except DocumentConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except TooManyAttempts:
        raise HTTPException(429, "操作过于频繁，请稍后重试", headers={"Retry-After": "60"}) from None
    except InvalidLogin:
        raise HTTPException(401, "账号或密码错误，或账号已停用", headers={"WWW-Authenticate": "Bearer"}) from None


@router.get("/status")
def auth_status(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"enabled": request.app.state.accounts is not None}


@router.post("/login")
def login(body: Login, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return mutate(request.app.state.accounts.login, body.username, body.password.get_secret_value(), address(request))


@router.get("/me")
def me(request: Request):
    return request.state.user


@router.get("/organization")
def organization(request: Request):
    scope = getattr(request.state, "scope_info", None)
    return {"tenancy": bool(scope), "tenant": scope.name if scope else None,
            "tenant_id": scope.tenant if scope else None}


@router.post("/logout")
def logout(request: Request):
    request.app.state.accounts.logout(request.state.jti)
    return {"ok": True}


@router.put("/password")
def change_password(body: Change, request: Request):
    mutate(request.app.state.accounts.change_password, request.state.user,
           body.old_password.get_secret_value(), body.new_password.get_secret_value(), address(request))
    return {"ok": True}


@router.get("/users")
def list_users(request: Request):
    return request.app.state.accounts.users()


@router.post("/users", status_code=201)
def create_user(body: NewUser, request: Request):
    return mutate(request.app.state.accounts.create, body.username, body.password.get_secret_value(), body.role)


@router.put("/users/{user_id}")
def update_user(user_id: UUID, body: Update, request: Request):
    return mutate(request.app.state.accounts.update, request.state.user["id"], str(user_id),
                  body.revision, body.role, body.enabled, body.password.get_secret_value() if body.password else None)
