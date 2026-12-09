# -*- coding: utf-8 -*-
"""
索引效果测试 —— 对应统一要求"说明索引的作用"。

默认只做只读取证（不破坏演示库），把证据写到 tests/out/index_evidence.json，
报告里可直接引用。想拿到"建索引前 vs 建索引后"的执行计划对比，显式开：

    $env:SEEKDB_INDEX_REBUILD=1   # PowerShell（WSL 里用 export）
    python -m pytest tests/test_index_effect.py -v -s

⚠ 开这个开关会 DROP/重建 vi_book，5 万行 HNSW 重建可能要几分钟，
  且期间语义检索会退化成全量算距离 —— 不要在答辩开始前一刻跑。

说明：本文件用 embedder.encode_fake 造伪向量，只为复用同一条 SQL 形状
      取执行计划；报告里的"命中数/相似度"必须用真实模型跑 demo.py 得出。
"""
import json
import os
import time

import pytest

import config
import db
import embedder
from conftest import HAS_DB   # noqa: F401

pytestmark = pytest.mark.skipif(not HAS_DB, reason="SeekDB 不可达")

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
REBUILD = os.environ.get("SEEKDB_INDEX_REBUILD", "0") == "1"
VEC_SQL_TPL = ("SELECT b.id, b.title FROM books b "
               "WHERE b.visibility='public' ORDER BY cosine_distance(b.embedding, %s) "
               "APPROXIMATE LIMIT 10")


def _fake_vec():
    return db.vec_literal(embedder.encode_fake(["索引效果取证用文本"])[0])


def _sql():
    return VEC_SQL_TPL.replace("%s", _fake_vec())


def _count_books(d):
    with d._conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM books")
        return cur.fetchone()["n"]


def _time_query(d, sql, n=3):
    best, plans = None, []
    for _ in range(n):
        t0 = time.perf_counter()
        with d._conn.cursor() as cur:
            cur.execute(sql)
            cur.fetchall()
        best = min(best or 9e9, time.perf_counter() - t0)
    with d._conn.cursor() as cur:
        try:
            cur.execute("EXPLAIN " + sql)
            plans = cur.fetchall()
        except Exception as e:                              # noqa: BLE001
            plans = [{"explain_error": f"{type(e).__name__}: {e}"}]
    return best, plans


def _plan_text(plans):
    return json.dumps(plans, ensure_ascii=False, default=str)


def test_1_vector_index_exists(admin_dao):
    """表里必须真的存在向量索引，否则语义检索等于全表算距离。"""
    if _count_books(admin_dao) == 0:
        pytest.skip("库里还没有图书数据，先跑 python init_db.py --fake-embed")
    found = None
    with admin_dao._conn.cursor() as cur:
        for probe in ("SHOW INDEX FROM books",
                      "SHOW VECTOR INDEX ON books",
                      "SELECT INDEX_NAME, INDEX_TYPE FROM information_schema.statistics "
                      "WHERE TABLE_SCHEMA=%s AND TABLE_NAME='books'"):
            try:
                cur.execute(probe, (config.DB["database"],)
                            if probe.startswith("SELECT") else ())
                found = cur.fetchall()
                break
            except Exception:                               # noqa: BLE001
                continue
    assert found is not None, "三种索引查询语法都不支持，需改用 seekdb 专用视图并更新此用例"
    flat = _plan_text(found)
    assert "vi_book" in flat, f"未看到 vi_book，实际索引清单：{flat[:400]}"


def test_2_semantic_query_plan(admin_dao):
    """语义查询的执行计划：记下是否命中 vi_book / 是否 APPROXIMATE。"""
    if _count_books(admin_dao) == 0:
        pytest.skip("空库的执行计划没有意义")
    ms, plan = _time_query(admin_dao, _sql())
    os.makedirs(OUT_DIR, exist_ok=True)
    ev = {"query_ms_min": round(ms * 1000, 2),
          "explain": plan,
          "books": _count_books(admin_dao),
          "note": "伪向量仅用于取计划；性能与命中数据请用真实模型跑 demo.py"}
    with open(os.path.join(OUT_DIR, "index_evidence.json"), "w", encoding="utf-8") as f:
        json.dump(ev, f, ensure_ascii=False, indent=2)
    print(f"\n[索引取证] TopK 语义查询最快一轮 {ms*1000:.1f} ms，"
          f"计划见 tests/out/index_evidence.json")

@pytest.mark.skipif(not REBUILD, reason="只读取证模式；设 SEEKDB_INDEX_REBUILD=1 才做删建对比")
def test_3_vector_index_on_off(admin_dao):
    """
    建索引 vs 不建索引 的耗时与执行计划对比（报告第 4 节的表格数据）。
    数据量太小时差异不显著，用例只记录不断言性能，结论由报告文字说明。
    """
    n = _count_books(admin_dao)
    if n < 200:
        pytest.skip(f"仅 {n} 行，删建索引的对比没有统计意义（建议导入 5 万行后再跑）")
    sql = _sql()

    with_idx_ms, with_idx_plan = _time_query(admin_dao, sql)

    with admin_dao._conn.cursor() as cur:
        cur.execute("DROP INDEX vi_book ON books")
    admin_dao._conn.commit()
    try:
        no_idx_ms, no_idx_plan = _time_query(admin_dao, sql)
    finally:                                    # 无论断言结果如何都要把索引建回来
        with admin_dao._conn.cursor() as cur:
            cur.execute("CREATE VECTOR INDEX vi_book ON books(embedding) "
                        "WITH (distance = cosine, type = hnsw, m = 16, "
                        "ef_construction = 200)")
        admin_dao._conn.commit()

    os.makedirs(OUT_DIR, exist_ok=True)
    ev = {"rows": n,
          "without_index_ms": round(no_idx_ms * 1000, 2),
          "with_index_ms": round(with_idx_ms * 1000, 2),
          "speedup": round(no_idx_ms / with_idx_ms, 2) if with_idx_ms else None,
          "explain_without": no_idx_plan, "explain_with": with_idx_plan}
    with open(os.path.join(OUT_DIR, "index_ab.json"), "w", encoding="utf-8") as f:
        json.dump(ev, f, ensure_ascii=False, indent=2)
    print(f"\n[AB 对比] 无索引 {no_idx_ms*1000:.1f} ms → 有索引 {with_idx_ms*1000:.1f} ms")
    assert with_idx_ms <= no_idx_ms * 1.5, "加了索引反而慢很多，需检查 HNSW 参数或数据量"


def test_4_like_vs_semantic_hits(admin_dao):
    """
    中期定的答辩 Query：LIKE 必 0 命中，语义必须有结果 —— 这是"智能"的量化证据。
    （用真实模型跑 demo.py 更严谨，本用例只保证 SQL 通路不报错。）
    """
    if _count_books(admin_dao) == 0:
        pytest.skip("空库")
    q = "讲讲明朝财政改革的书籍"
    like = admin_dao.like_search(q, top_k=10)
    sem = admin_dao.semantic_search(q, top_k=10, fake_embed=True)
    assert isinstance(like, list) and len(sem) > 0, "语义检索在纯向量列上不应空返回"
    if like:
        print(f"\n[提示] 该库里 LIKE 也能命中 {len(like)} 条，"
              f"答辩痛点 Query 需换措辞（见 README 第七节）")
