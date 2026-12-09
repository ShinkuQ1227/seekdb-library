# -*- coding: utf-8 -*-
"""
测试公共夹具。

注意：这里出现的 SQL 只用于"搭建测试场景 / 清理现场"，
业务操作一律走 dao.py —— 与统一要求"关键校验不得只在服务端之外做"一致。

跑法：
    cd SEEKDB
    python -m pytest tests -v
SeekDB 连不上时全部需要库的用例自动 skip，不会误报失败。
"""
import os
import sys
import uuid

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import config          # noqa: E402
import db              # noqa: E402
import dao             # noqa: E402


def _connect_ok():
    try:
        c = db.connect("admin")
        with c.cursor() as cur:
            cur.execute("USE " + config.DB["database"])
            cur.execute("SELECT COUNT(*) AS n FROM books")
        c.close()
        return True
    except Exception as e:                                  # noqa: BLE001
        # 连不上 / 库没建 / 数据没灌，三种情况都算未就绪：
        # 用例整组 skip（不误报失败），但输出里会写清缺哪一步。
        print(f"[conftest] SeekDB 未就绪（连接/建库/导数据三选一没做）："
              f"{type(e).__name__}: {e}")
        return False


HAS_DB = _connect_ok()
needs_db = pytest.mark.skipif(not HAS_DB, reason="SeekDB 不可达（请先启动实例并跑 init_db.py）")


def actor(reader_id=1, name="测试管理员", role="admin", max_borrow=config.DEFAULT_MAX_BORROW):
    return dao.Actor(reader_id=reader_id, name=name, role=role, max_borrow=max_borrow)


def dao_for(reader_id, name, role, max_borrow=None):
    a = dao.Actor(reader_id=reader_id, name=name, role=role,
                  max_borrow=max_borrow or config.DEFAULT_MAX_BORROW)
    return dao.LibraryDAO(a)


@pytest.fixture
def admin_dao():
    d = dao_for(1, "测试管理员", "admin")
    try:
        yield d
    finally:
        d.close()


@pytest.fixture
def uid():
    """短唯一后缀，避免并发/重复跑撞 ISBN。"""
    return uuid.uuid4().hex[:8]


@pytest.fixture
def seeded(admin_dao):
    """
    准备一个干净的测试场景：
      - 2 名读者（1 普通读者 + 1 借满上限的读者）
      - 1 本库存 1 的书
    返回 dict。用完自动删除（借阅记录靠外键级联或显式删）。
    """
    if not HAS_DB:
        pytest.skip("SeekDB 不可达")
    tag = uuid.uuid4().hex[:8]
    ids = {}
    ids["book"] = _insert_book(admin_dao, tag, stock=1, title=f"测试图书{tag}")
    ids["r1"] = _insert_reader(admin_dao, f"读者甲{tag}", "reader")
    ids["r2"] = _insert_reader(admin_dao, f"读者乙{tag}", "reader")
    ids["tag"] = tag
    yield ids
    _cleanup(admin_dao, ids)


def _insert_book(d, tag, stock=1, title=None, visibility="public"):
    b = d.create_book({"title": title or f"测试图书{tag}",
                       "author": f"作者{tag}",
                       "publisher": "测试出版社",
                       "isbn": f"978-TEST-{tag}",
                       "summary": f"这是编号 {tag} 的测试图书简介，用于自动化用例。",
                       "visibility": visibility},
                      stock=stock, compute_vector=True, fake_embed=True)
    return b["id"]


def _insert_reader(d, name, role):
    with d._conn.cursor() as cur:
        cur.execute("INSERT INTO readers(name, phone, role, max_borrow, pwd_hash) "
                    "VALUES (%s,%s,%s,%s,%s)",
                    (name, "139" + name[-4:].ljust(4, "0"), role,
                     config.DEFAULT_MAX_BORROW, db.hash_pwd(config.SEED_DEFAULT_PWD)))
        d._conn.commit()
        return cur.lastrowid


def _cleanup(d, ids):
    conn = d._conn
    with conn.cursor() as cur:
        cur.execute("DELETE FROM borrow_records WHERE book_id=%s", (ids["book"],))
        cur.execute("DELETE FROM books WHERE id=%s", (ids["book"],))
        for k in ("r1", "r2"):
            cur.execute("DELETE FROM borrow_records WHERE reader_id=%s", (ids[k],))
            cur.execute("DELETE FROM readers WHERE reader_id=%s", (ids[k],))
    conn.commit()
