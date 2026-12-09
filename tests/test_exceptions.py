# -*- coding: utf-8 -*-
"""
异常处理测试 —— 对应统一要求列举的六类异常，逐类一条，答辩可按类演示。

  ① InvalidInput      非法输入
  ② DuplicateOp       重复操作
  ③ PermissionDenied  无权限操作
  ④ BizConflict       业务约束冲突
  ⑤ NotFound          数据不存在
  ⑥ StepFailed        关键步骤失败（已回滚）

第一组不需要连数据库（校验在 dao 层最前面），
第二组需要 SeekDB 在线，连不上自动 skip。
"""
import pytest

import config
import db
import dao
from conftest import HAS_DB, dao_for, _insert_book, _insert_reader   # noqa: F401


class _Null:
    """占位连接：让"根本没走到 SQL"的用例也能构造 DAO。"""


def _dao(role="reader", reader_id=1):
    return dao.LibraryDAO(dao.Actor(reader_id=reader_id, name="无库测试", role=role),
                          conn=_Null())


# =====================================================================
#  第一组：不碰数据库也能证明校验在服务端（不是前端限制）
# =====================================================================
def test_01_invalid_input_without_db():
    d = _dao("admin", 1)
    bad = [
        ({"title": "", "isbn": "x"}, "空书名"),
        ({"title": "书" * 300, "isbn": "x"}, "超长书名"),
        ({"title": "正常书", "isbn": ""}, "空 ISBN"),
        ({"title": "正常书", "isbn": "978-1", "visibility": "secret"}, "白名单外的可见性"),
    ]
    for fields, why in bad:
        with pytest.raises(db.InvalidInput, match=".+"):
            d.create_book(fields)


def test_03_permission_denied_without_db():
    d = _dao("reader", 7)
    for op in (lambda: d.create_book({"title": "x", "isbn": "y"}),
               lambda: d.delete_book(1),
               lambda: d.update_book(1, {"title": "x"}),
               lambda: d.all_borrows()):
        with pytest.raises(db.PermissionDenied):
            op()
    # 读者不能访问他人借阅记录
    with pytest.raises(db.PermissionDenied):
        d.my_borrows(reader_id=8)
    with pytest.raises(db.PermissionDenied):
        d.borrow(1, on_behalf_of=8)


def test_01_search_input_validation():
    d = _dao("admin", 1)
    with pytest.raises(db.InvalidInput):
        d.semantic_search("   ")
    with pytest.raises(db.InvalidInput):
        d.like_search("")
    with pytest.raises(db.InvalidInput):
        d.get_book(0)


def test_exception_hierarchy_is_unified():
    """app 层只需捕获 LibError 基类即可覆盖全部业务异常 —— 分层设计的证据。"""
    for cls in (db.InvalidInput, db.DuplicateOp, db.PermissionDenied,
                db.BizConflict, db.NotFound, db.StepFailed):
        assert issubclass(cls, db.LibError)
    assert db.StepFailed("x").kind == "step_failed_rolled_back"


def test_vector_dim_guard():
    """维度不符必须在进 SQL 前被拦下（建表 VECTOR(512) 与模型维度绑死）。"""
    assert len(db.vec_literal([0.1] * config.EMBED_DIM)) > 10
    with pytest.raises(db.InvalidInput):
        db.vec_literal([0.1] * (config.EMBED_DIM - 1))


def test_password_hash_never_plaintext():
    h = db.hash_pwd("s3cret")
    assert len(h) == 64 and "s3cret" not in h
    assert db.verify_pwd("s3cret", h) and not db.verify_pwd("wrong", h)
    assert not db.verify_pwd("anything", "")        # 未设口令的账号不放行


# =====================================================================
#  第二组：真实库
# =====================================================================
pytestmark_db = pytest.mark.skipif(not HAS_DB, reason="SeekDB 不可达")


@pytest.mark.skipif(not HAS_DB, reason="SeekDB 不可达")
def test_05_not_found(admin_dao):
    with pytest.raises(db.NotFound):
        admin_dao.get_book(99999999)
    with pytest.raises(db.NotFound):
        admin_dao.borrow(99999999, on_behalf_of=1)
    with pytest.raises(db.NotFound):
        admin_dao.delete_book(99999999)
    with pytest.raises(db.NotFound):
        admin_dao.give_back(99999999)
    with pytest.raises(db.NotFound):
        admin_dao.create_book({"title": "类别不存在", "isbn": "978-NOCAT-1",
                               "category_id": 98765432})


@pytest.mark.skipif(not HAS_DB, reason="SeekDB 不可达")
def test_02_duplicate_isbn(admin_dao, uid):
    bid = _insert_book(admin_dao, uid)
    with pytest.raises(db.DuplicateOp):
        admin_dao.create_book({"title": f"重复{uid}", "isbn": f"978-TEST-{uid}"})
    n = admin_dao.list_books(keyword=f"重复{uid}", size=10)
    assert n == [], "重复入库被拒后不应留下任何脏行"
    with admin_dao._conn.cursor() as cur:
        cur.execute("DELETE FROM books WHERE id=%s", (bid,))
    admin_dao._conn.commit()

@pytest.mark.skipif(not HAS_DB, reason="SeekDB 不可达")
def test_04_biz_conflict_stock_and_limit(seeded, admin_dao, uid):
    bid, rid = seeded["book"], seeded["r1"]
    with dao_for(rid, "读者甲", "reader") as rd:
        rd.borrow(bid, on_behalf_of=rid)
        with pytest.raises(db.BizConflict):          # 库存耗尽
            admin_dao.borrow(bid, on_behalf_of=seeded["r2"])
    with dao_for(rid, "读者甲", "reader") as rd:
        rd.give_back(_record_of(admin_dao, bid, rid))
    extra = [_insert_book(admin_dao, f"{uid}{i}", stock=3) for i in range(4)]
    with admin_dao._conn.cursor() as cur:
        cur.execute("UPDATE readers SET max_borrow=2 WHERE reader_id=%s", (rid,))
    admin_dao._conn.commit()
    with dao_for(rid, "读者甲", "reader") as rd:
        for b in extra[:2]:
            rd.borrow(b, on_behalf_of=rid)
        with pytest.raises(db.BizConflict):          # 超出借阅上限
            rd.borrow(extra[2], on_behalf_of=rid)
    _drop_books(admin_dao, extra)


@pytest.mark.skipif(not HAS_DB, reason="SeekDB 不可达")
def test_06_step_failed_leaves_db_untouched(seeded, admin_dao, monkeypatch):
    """⑥ 关键步骤失败：必须已回滚，库里不留半成品。"""
    bid, rid = seeded["book"], seeded["r1"]
    conn = admin_dao._conn
    orig = conn.cursor

    class _Boom:
        def __init__(self, c):
            self.c = c

        def execute(self, sql, args=None):
            if "UPDATE books SET stock_available = stock_available - 1" in sql:
                raise RuntimeError("故障注入")
            return self.c.execute(sql, args)

        def __getattr__(self, n):
            return getattr(self.c, n)

        def __enter__(self):
            self.c.__enter__()
            return self

        def __exit__(self, *e):
            return self.c.__exit__(*e)

    monkeypatch.setattr(conn, "cursor", lambda *a, **k: _Boom(orig(*a, **k)))
    with pytest.raises(db.StepFailed) as ei:
        admin_dao.borrow(bid, on_behalf_of=rid)
    monkeypatch.undo()
    assert "回滚" in str(ei.value), "异常文案必须告诉用户已回滚"
    assert _stock_of(admin_dao, bid) == 1
    assert _record_of(admin_dao, bid, rid, allow_empty=True) is None


# =====================================================================
#  注入与账号级权限（统一要求"不得仅前端限制"的硬证据）
# =====================================================================
@pytest.mark.skipif(not HAS_DB, reason="SeekDB 不可达")
def test_sql_injection_is_parameterized(admin_dao):
    payload = "x'; DROP TABLE books; --"
    rows = admin_dao.list_books(keyword=payload, size=5)      # 只当普通字符串匹配
    assert rows == [], "注入串不应匹配任何书名"
    with admin_dao._conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM books")        # 表还在
        assert cur.fetchone()["n"] >= 0


@pytest.mark.skipif(not HAS_DB, reason="SeekDB 不可达")
def test_no_privilege_direct_sql():
    """
    ★ 权限证据链第三层：绕开 app.py 与 dao.py，用读者数据库账号直连，
      验证 books 的 UPDATE / DELETE 被数据库本身拒绝。
      若 spike2 证明 seekdb 单机版不支持 GRANT，本用例 skip，
      报告中如实写"降级为 dao 层服务端鉴权（第二层）"。
    """
    if not config.USE_ROLE_ACCOUNTS:
        pytest.skip("config.USE_ROLE_ACCOUNTS=False：未启用读者账号，仅第二层鉴权")
    try:
        conn = db.connect("reader", autocommit=True)
    except Exception as e:                                    # noqa: BLE001
        pytest.skip(f"lib_reader 账号不可用：{type(e).__name__}: {e}")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM books")    # 授权项：必须可用
            assert cur.fetchone()["n"] >= 0
            for sql in ("DELETE FROM books WHERE 1=0",
                        "UPDATE books SET stock_available=0 WHERE 1=0",
                        "UPDATE readers SET role='admin' WHERE 1=0"):
                with pytest.raises(Exception) as ei:
                    cur.execute(sql)
                msg = str(ei.value).lower()
                assert ("denied" in msg or "privilege" in msg or "权限" in msg), \
                    f"报错不像权限问题，需人工判读：{ei.value}"
    finally:
        conn.close()


@pytest.mark.skipif(not HAS_DB, reason="SeekDB 不可达")
def test_login_wrong_password_is_denied(admin_dao, uid):
    name = f"登录测试{uid}"
    rid = _insert_reader(admin_dao, name, "reader")
    assert dao.authenticate(name, config.SEED_DEFAULT_PWD).reader_id == rid
    with pytest.raises(db.PermissionDenied):
        dao.authenticate(name, "错误口令")
    with pytest.raises(db.NotFound):
        dao.authenticate(f"不存在{uid}", config.SEED_DEFAULT_PWD)
    with admin_dao._conn.cursor() as cur:
        cur.execute("DELETE FROM readers WHERE reader_id=%s", (rid,))
    admin_dao._conn.commit()


# ---------------------------------------------------------------- 小工具
def _stock_of(d, bid):
    return d.get_book(bid)["stock_available"]


def _record_of(d, bid, rid, allow_empty=False):
    with d._conn.cursor() as cur:
        cur.execute("SELECT id FROM borrow_records WHERE book_id=%s AND reader_id=%s "
                    "AND status IN ('borrowed','overdue')", (bid, rid))
        row = cur.fetchone()
    if row is None and not allow_empty:
        pytest.fail("预期存在未归还记录，实际没有")
    return row["id"] if row else None


def _drop_books(d, ids):
    with d._conn.cursor() as cur:
        ph = ",".join(["%s"] * len(ids))
        cur.execute("DELETE FROM borrow_records WHERE book_id IN (%s)" % ph, ids)
        cur.execute("DELETE FROM books WHERE id IN (%s)" % ph, ids)
    d._conn.commit()
