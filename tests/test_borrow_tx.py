# -*- coding: utf-8 -*-
"""
借阅事务测试 —— 对应统一要求"一致性场景（至少 1 个）"。

证明三件事（答辩现场可直接跑 pytest -v 给老师看）：
  1. 正常借还：库存扣减/归还加回，记录状态闭环
  2. 中途失败：事务 ROLLBACK，库里既没有借阅记录、库存也没变
  3. 并发抢同一本仅剩 1 册的书：恰好 1 人成功，绝不超卖、不为负

运行： python -m pytest tests/test_borrow_tx.py -v
"""
import threading

import pytest

import config
import db
from conftest import HAS_DB, dao_for, _insert_book, _insert_reader   # noqa: F401

pytestmark = pytest.mark.skipif(not HAS_DB, reason="SeekDB 不可达")


def _stock(d, book_id):
    return d.get_book(book_id)["stock_available"]


def _rows(d, sql, args=None):
    with d._conn.cursor() as cur:
        cur.execute(sql, args or [])
        return cur.fetchall()


def _count(d, sql, args=None):
    return _rows(d, sql, args)[0]["n"]


# ------------------------------------------------------------------ 1 正常流程
def test_borrow_then_return_roundtrip(seeded, admin_dao):
    bid, rid = seeded["book"], seeded["r1"]
    assert _stock(admin_dao, bid) == 1

    r = dao_for(rid, "读者甲", "reader").borrow(bid)
    assert r["record_id"] > 0 and r["due_date"]
    assert _stock(admin_dao, bid) == 0, "借出后可借库存必须 -1"
    got = _rows(admin_dao, "SELECT * FROM borrow_records WHERE id=%s", (r["record_id"],))[0]
    assert got["status"] == "borrowed" and got["reader_id"] == rid

    dao_for(rid, "读者甲", "reader").give_back(r["record_id"])
    assert _stock(admin_dao, bid) == 1, "归还后可借库存必须回到原值"
    got = _rows(admin_dao, "SELECT * FROM borrow_records WHERE id=%s", (r["record_id"],))[0]
    assert got["status"] == "returned" and got["return_date"] is not None


def test_borrow_stock_zero_rejected(seeded, admin_dao):
    bid, rid, rid2 = seeded["book"], seeded["r1"], seeded["r2"]
    admin_dao.borrow(bid, on_behalf_of=rid)          # 唯一一册已被借走
    with pytest.raises(db.BizConflict):              # 另一个账号来借 -> 库存为 0
        admin_dao.borrow(bid, on_behalf_of=rid2)
    assert _stock(admin_dao, bid) == 0
    assert _count(admin_dao, "SELECT COUNT(*) n FROM borrow_records WHERE book_id=%s "
                             "AND status IN ('borrowed','overdue')", (bid,)) == 1


# ------------------------------------------------------------------ 2 中途失败回滚
def test_midway_failure_rolls_back(seeded, admin_dao, monkeypatch):
    """
    在 INSERT 之后、UPDATE 库存之前注入故障，验证 StepFailed + 完全回滚。
    这条用例就是报告里"原子性"那段的机器证明。
    """
    bid, rid = seeded["book"], seeded["r1"]
    conn = admin_dao._conn
    orig_cursor = conn.cursor

    class _Boom:
        def __init__(self, cur):
            self._cur = cur

        def execute(self, sql, args=None):
            if "stock_available = stock_available - 1" in sql:
                raise RuntimeError("模拟：库存更新步骤故障")
            return self._cur.execute(sql, args)

        def __getattr__(self, name):
            return getattr(self._cur, name)

        def __enter__(self):
            self._cur.__enter__()
            return self

        def __exit__(self, *exc):
            return self._cur.__exit__(*exc)

    monkeypatch.setattr(conn, "cursor", lambda *a, **k: _Boom(orig_cursor(*a, **k)))
    with pytest.raises(db.StepFailed):
        admin_dao.borrow(bid, on_behalf_of=rid)
    monkeypatch.undo()

    assert _stock(admin_dao, bid) == 1, "回滚后库存必须回到借书前的值"
    assert _count(admin_dao, "SELECT COUNT(*) n FROM borrow_records WHERE book_id=%s",
                  (bid,)) == 0, "回滚后不能留下半条借阅记录"
# ------------------------------------------------------------------ 3 并发不超卖
def test_concurrent_borrow_no_oversell(admin_dao, uid):
    """
    N 个读者同时抢同一本 stock=1 的书。
    预期：恰好 1 人成功；库存落到 0 且绝不为负；只有 1 条未归还记录。
    这是 SELECT ... FOR UPDATE 行锁存在的唯一理由 —— 没有它，
    两个事务会同时读到 stock_available=1，各自 -1，把库存扣成 -1。
    """
    n_threads = 8
    bid = _insert_book(admin_dao, uid, stock=1, title=f"孤本{uid}")
    rids = [_insert_reader(admin_dao, f"抢书者{uid}_{i}", "reader")
            for i in range(n_threads)]
    admin_dao._conn.commit()

    results, barrier = [], threading.Barrier(n_threads)

    def worker(rid):
        d = dao_for(rid, f"抢书者{rid}", "reader")
        try:
            barrier.wait(timeout=30)
            d.borrow(bid, on_behalf_of=rid)
            results.append(("ok", rid))
        except (db.BizConflict, db.NotFound, db.DuplicateOp, db.StepFailed) as e:
            results.append(("reject", type(e).__name__))
        except Exception as e:                              # noqa: BLE001
            results.append(("unexpected", f"{type(e).__name__}: {e}"))
        finally:
            d.close()

    ts = [threading.Thread(target=worker, args=(r,)) for r in rids]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=60)

    ok = [x for x in results if x[0] == "ok"]
    bad = [x for x in results if x[0] == "unexpected"]
    assert not bad, f"出现未定义异常（并发路径没兜住）：{bad}"
    assert len(ok) == 1, f"必须恰好 1 人借到，实际 {len(ok)} 人：{results}"
    assert _stock(admin_dao, bid) == 0, "库存必须刚好为 0，不能是负数"
    assert _count(admin_dao, "SELECT COUNT(*) n FROM borrow_records WHERE book_id=%s "
                             "AND status IN ('borrowed','overdue')", (bid,)) == 1

    conn = admin_dao._conn
    with conn.cursor() as cur:
        cur.execute("DELETE FROM borrow_records WHERE book_id=%s", (bid,))
        cur.execute("DELETE FROM books WHERE id=%s", (bid,))
        cur.execute("DELETE FROM readers WHERE reader_id IN (%s)"
                    % ",".join(["%s"] * len(rids)), rids)
    conn.commit()


# ------------------------------------------------------------------ 4 上限/重复/续借
def test_max_borrow_limit_enforced(seeded, admin_dao, uid):
    """超出借阅上限（统一要求列举的业务约束之一）：改上限为 2，借第 3 本必须被拒。"""
    rid = seeded["r1"]
    conn = admin_dao._conn
    with conn.cursor() as cur:
        cur.execute("UPDATE readers SET max_borrow=2 WHERE reader_id=%s", (rid,))
    conn.commit()
    extra = [_insert_book(admin_dao, f"{uid}{i}", stock=5) for i in range(3)]
    with _Reader(rid) as rd:
        for b in extra[:2]:
            rd.borrow(b, on_behalf_of=rid)
        with pytest.raises(db.BizConflict):
            rd.borrow(extra[2], on_behalf_of=rid)
    assert _count(admin_dao, "SELECT COUNT(*) n FROM borrow_records WHERE reader_id=%s "
                             "AND status='borrowed'", (rid,)) == 2
    with conn.cursor() as cur:
        cur.execute("DELETE FROM borrow_records WHERE book_id IN (%s)"
                    % ",".join(["%s"] * 3), extra)
        cur.execute("DELETE FROM books WHERE id IN (%s)" % ",".join(["%s"] * 3), extra)
    conn.commit()


def test_duplicate_borrow_rejected(seeded, admin_dao):
    bid, rid = seeded["book"], seeded["r1"]
    with _Reader(rid) as rd:
        rd.borrow(bid, on_behalf_of=rid)
        with pytest.raises(db.DuplicateOp):
            rd.borrow(bid, on_behalf_of=rid)
    assert _stock(admin_dao, bid) == 0, "被拒的重复借阅不能重复扣库存"


def test_double_return_rejected(seeded, admin_dao):
    bid, rid = seeded["book"], seeded["r1"]
    with _Reader(rid) as rd:
        rec = rd.borrow(bid, on_behalf_of=rid)["record_id"]
        rd.give_back(rec)
        with pytest.raises(db.DuplicateOp):
            rd.give_back(rec)
    assert _stock(admin_dao, bid) == 1, "重复归还不能把库存加两次"


def test_renew_extends_due_date(seeded, admin_dao):
    bid, rid = seeded["book"], seeded["r1"]
    with _Reader(rid) as rd:
        rec = rd.borrow(bid, on_behalf_of=rid)
        before = rec["due_date"]
        after = rd.renew(rec["record_id"])["due_date"]
        assert str(after) > str(before), "续借必须推后应还日期"
        with pytest.raises(db.BizConflict):
            rd.give_back(rec["record_id"])
            rd.renew(rec["record_id"])      # 已归还不可续借


def test_delete_book_blocked_while_on_loan(seeded, admin_dao):
    """有未归还记录的书不可删除 —— 保护借阅历史完整性（引用完整性场景）。"""
    bid, rid = seeded["book"], seeded["r1"]
    with _Reader(rid) as rd:
        rd.borrow(bid, on_behalf_of=rid)
    with pytest.raises(db.BizConflict):
        admin_dao.delete_book(bid)
    assert _stock(admin_dao, bid) == 0, "删除被拒后书和库存都应原样存在"
# ------------------------------------------------------------------ 辅助
class _Reader:
    """以某个读者身份临时建一条连接调用 DAO，用完立刻断开（避免连接泄漏）。"""

    def __init__(self, reader_id, name="读者"):
        self.d = dao_for(reader_id, name, "reader")

    def __enter__(self):
        return self.d

    def __exit__(self, *exc):
        self.d.close()
        return False


def test_all_borrows_visible_to_admin(seeded, admin_dao):
    """管理员可查看全部借阅（统计/管理视图），读者只能看自己的。"""
    bid, rid = seeded["book"], seeded["r1"]
    with _Reader(rid) as rd:
        rd.borrow(bid, on_behalf_of=rid)
        mine = rd.my_borrows()
        assert mine, "借阅后读者的视图不应为空"
        for m in mine:                      # 逐条回查：前端能看到的不等于只能看到自己的
            assert _count(admin_dao, "SELECT COUNT(*) n FROM borrow_records "
                          "WHERE id=%s AND reader_id=%s", (m["record_id"], rid)) == 1, \
                "读者的借阅视图混入了他人记录"
    allr = admin_dao.all_borrows(limit=5)
    assert isinstance(allr, list)
