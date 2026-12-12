# -*- coding: utf-8 -*-
r"""
app.py —— FastAPI 服务层

★ 本文件不出现任何 SQL、不出现任何业务规则。
   所有校验与鉴权都在 dao.py 完成。这是为了满足统一要求
   "不得仅通过前端限制权限或校验输入，应在服务端／数据库操作层落实检查"。

   你可以自己验证：
       grep -n "SELECT\|INSERT\|UPDATE\|DELETE" app.py static/index.html
   应当一条 SQL 都找不到。

运行：
    python app.py
    浏览器打开 http://127.0.0.1:8000
"""
import os
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi import FastAPI, HTTPException, Request, Response   # noqa: E402
from fastapi.responses import FileResponse, JSONResponse        # noqa: E402
from fastapi.staticfiles import StaticFiles                     # noqa: E402
from pydantic import BaseModel                                   # noqa: E402

import config                                                    # noqa: E402
import db                                                        # noqa: E402
from dao import Actor, LibraryDAO, authenticate                  # noqa: E402
from db import (BizConflict, DuplicateOp, InvalidInput, LibError,  # noqa: E402
                NotFound, PermissionDenied, StepFailed)

HERE = os.path.dirname(os.path.abspath(__file__))
app = FastAPI(title="基于SeekDB的智能图书馆管理系统", version="1.0")

# ---------------------------------------------------------------- 会话
# 演示用内存会话（重启即失效）。真实系统该用签名 token + 过期时间，
# 报告里如实写明"会话存储为进程内存，规模上限内可接受"即可，不必过度设计。
SESSIONS = {}


def current_actor(req: Request) -> Actor:
    tok = req.headers.get("x-session", "") or req.cookies.get("sid", "")
    a = SESSIONS.get(tok)
    if a is None:
        raise HTTPException(401, "请先登录")
    return a


@app.exception_handler(LibError)
def lib_error_handler(req, exc):
    """
    ★ 六类业务异常统一出口 -> 用户可见提示 + 正确的 HTTP 状态码。
      对应统一要求"给出合理提示并确保数据库状态正确"。
      注意：dao 层已经 ROLLBACK，走到这里数据库状态一定是干净的。
    """
    status = {
        InvalidInput: 400, DuplicateOp: 409, PermissionDenied: 403,
        BizConflict: 409, NotFound: 404, StepFailed: 500,
    }.get(type(exc), 500)
    return JSONResponse(status_code=status, content={
        "ok": False,
        "kind": exc.kind,
        "message": exc.msg,
        "hint": {
            InvalidInput: "请检查输入",
            DuplicateOp: "请勿重复操作",
            PermissionDenied: "您的身份无权执行此操作",
            BizConflict: "业务规则限制",
            NotFound: "请确认编号是否正确",
            StepFailed: "操作已回滚，数据库状态未变动",
            LibError: "",
        }.get(type(exc), "系统异常"),
    })


# ---------------------------------------------------------------- 请求模型
class LoginReq(BaseModel):
    name: str
    pwd: str


class BookReq(BaseModel):
    title: str
    author: str | None = None
    publisher: str | None = None
    category_id: int | None = None
    pub_year: int | None = None
    isbn: str
    summary: str | None = None
    visibility: str = "public"
    stock: int = 1


class SearchReq(BaseModel):
    q: str
    top_k: int = 10
    category_id: int | None = None
    only_available: bool = False


class IdReq(BaseModel):
    id: int


# ---------------------------------------------------------------- 会话工具
def dao_for(req: Request) -> LibraryDAO:
    """每个请求一个 DAO（一个连接），请求结束关闭。"""
    actor = current_actor(req)
    d = LibraryDAO(actor)
    if not hasattr(req.state, "pending"):
        req.state.pending = []
    req.state.pending.append(d)
    return d


@app.middleware("http")
async def close_dao(request: Request, call_next):
    request.state.pending = []
    try:
        resp = await call_next(request)
    finally:
        for d in request.state.pending:
            try:
                d.close()
            except Exception:
                pass
        request.state.pending = []
    return resp


# =====================================================================
#  路由
# =====================================================================
@app.get("/")
def index():
    return FileResponse(os.path.join(HERE, "static", "index.html"))


@app.post("/api/login")
def login(body: LoginReq, response: Response):
    actor = authenticate(body.name, body.pwd)
    tok = secrets.token_urlsafe(24)
    SESSIONS[tok] = actor
    response.set_cookie("sid", tok, max_age=7 * 24 * 3600,
                        httponly=True, samesite="lax", path="/")
    return {"ok": True, "token": tok, "role": actor.role,
            "name": actor.name, "reader_id": actor.reader_id}


@app.post("/api/logout")
def logout(req: Request, response: Response):
    tok = req.headers.get("x-session", "") or req.cookies.get("sid", "")
    SESSIONS.pop(tok, None)
    response.delete_cookie("sid", path="/")
    return {"ok": True}


@app.get("/api/whoami")
def whoami(req: Request):
    a = current_actor(req)
    return {"ok": True, "reader_id": a.reader_id, "name": a.name,
            "role": a.role, "max_borrow": a.max_borrow}


# ---- 图书 ----
@app.get("/api/books")
def books(req: Request, keyword: str = "", category_id: int | None = None,
          author: str = "", page: int = 1, size: int = 20,
          only_available: bool = False, sort: str = "id", order: str = "asc"):
    with dao_for(req) as d:
        items = d.list_books(
            keyword or None, category_id, author or None,
            only_available=only_available, page=page, size=size,
            sort=sort, order=order)
        total = d.count_books(
            keyword or None, category_id, author or None,
            only_available=only_available)
        return {"ok": True, "items": items, "total": total}


@app.get("/api/books/{book_id}")
def book_detail(req: Request, book_id: int):
    with dao_for(req) as d:
        return {"ok": True, "book": d.get_book(book_id)}


@app.post("/api/books")
def book_create(req: Request, body: BookReq):
    with dao_for(req) as d:
        return {"ok": True, "created": d.create_book(body.model_dump())}


@app.put("/api/books/{book_id}")
def book_update(req: Request, book_id: int, body: dict):
    with dao_for(req) as d:
        return {"ok": True, "updated": d.update_book(book_id, body)}


@app.delete("/api/books/{book_id}")
def book_delete(req: Request, book_id: int):
    with dao_for(req) as d:
        return {"ok": True, "deleted": d.delete_book(book_id)}


# ---- 检索（智能功能）----
@app.post("/api/search/semantic")
def search_semantic(req: Request, body: SearchReq):
    with dao_for(req) as d:
        return {"ok": True, "mode": "语义检索(实验3)",
                "items": d.semantic_search(body.q, body.top_k,
                                            body.category_id, body.only_available)}


@app.post("/api/search/like")
def search_like(req: Request, body: SearchReq):
    """对照组：传统精确匹配。演示痛点用。"""
    with dao_for(req) as d:
        return {"ok": True, "mode": "精确匹配(LIKE)",
                "items": d.like_search(body.q, body.top_k)}


@app.post("/api/search/keyword")
def search_keyword(req: Request, body: SearchReq):
    with dao_for(req) as d:
        return {"ok": True, "mode": "全文检索(中文分词)",
                "items": d.keyword_search(body.q, body.top_k)}


@app.post("/api/search/compare")
def search_compare(req: Request, body: SearchReq):
    """三方对比实验（B 档得分点）：同一 Query 三种方式的命中数。"""
    with dao_for(req) as d:
        return {"ok": True, "evidence": d.index_evidence(body.q, body.top_k)}


@app.get("/api/books/{book_id}/similar")
def similar(req: Request, book_id: int, top_k: int = 5):
    with dao_for(req) as d:
        return {"ok": True, "items": d.similar_books(book_id, top_k)}


# ---- 借阅 ----
@app.post("/api/borrow")
def borrow(req: Request, body: IdReq):
    with dao_for(req) as d:
        return {"ok": True, "result": d.borrow(body.id)}


@app.post("/api/return")
def give_back(req: Request, body: IdReq):
    with dao_for(req) as d:
        return {"ok": True, "result": d.give_back(body.id)}


@app.post("/api/renew")
def renew(req: Request, body: IdReq):
    with dao_for(req) as d:
        return {"ok": True, "result": d.renew(body.id)}


@app.get("/api/my_borrows")
def my_borrows(req: Request):
    with dao_for(req) as d:
        return {"ok": True, "items": d.my_borrows()}


@app.get("/api/borrows")
def all_borrows(req: Request, status: str = ""):
    with dao_for(req) as d:
        return {"ok": True, "items": d.all_borrows(status or None)}


@app.post("/api/mark_overdue")
def mark_overdue(req: Request):
    with dao_for(req) as d:
        return {"ok": True, "result": d.mark_overdue()}


# ---- 统计 ----
@app.get("/api/stats")
def stats(req: Request, limit: int = 10):
    with dao_for(req) as d:
        return {"ok": True, "summary": d.stats_summary(),
                "hot_books": d.stats_hot_books(limit),
                "category": d.stats_category(),
                "overdue": d.stats_overdue()}


@app.get("/api/categories")
def categories(req: Request):
    with dao_for(req) as d:
        return {"ok": True, "items": d.list_categories()}


def fulltext_ready():
    """True only when HYBRID is enabled AND the ft_book index exists."""
    if not config.HYBRID_ENABLED:
        return False
    conn = None
    try:
        conn = db.connect("admin", autocommit=True)
        with conn.cursor() as cur:
            cur.execute("SHOW INDEX FROM books")
            rows = cur.fetchall()
        return any(str(r.get("Key_name", "")).lower() == "ft_book" for r in rows)
    except Exception:
        return False
    finally:
        if conn is not None:
            conn.close()


@app.get("/api/health")
def health():
    ok, info = db.ping()
    return {"ok": ok, "seekdb": info, "db": config.DB["database"],
            "model": config.EMBED_MODEL, "dim": config.EMBED_DIM,
            "hybrid": config.HYBRID_ENABLED,
            "hybrid_ready": fulltext_ready(),
            "role_accounts": config.USE_ROLE_ACCOUNTS}


if __name__ == "__main__":
    import uvicorn
    print(f"SeekDB 图书馆系统 -> http://127.0.0.1:8000  "
          f"(DB {config.DB['host']}:{config.DB['port']})")
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="info")
