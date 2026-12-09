# -*- coding: utf-8 -*-
"""
Spike 1 · pymysql 直连 SeekDB + 跑通向量检索
预计耗时：半天。这是 W1 最重要的一步，通不通决定后面所有排期。

    python spikes/spike1_pymysql.py

判读：
  [1] 连接    -> 失败通常是端口/未启动/pid 残留，见 ensure.sh
  [2] 协议    -> VERSION() 里含 OceanBase/SeekDB 即确认 MySQL 协议可用
  [3] VECTOR  -> 建表/插入/取回 512 维
  [4] 精确检索 -> 不带 APPROXIMATE 的全量距离排序（一定可用，作为基线）
  [5] 近似检索 -> 带 HNSW 索引的 APPROXIMATE（中期已验证过，这里复现）
  [6] 事务回滚 -> 中期已验证，这里确认 pymysql 下 BEGIN/ROLLBACK 同样生效
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config            # noqa: E402
import db                # noqa: E402
from db import vec_literal   # noqa: E402

DIM = config.EMBED_DIM
PASS, FAIL = [], []


def check(name, fn):
    try:
        msg = fn()
        PASS.append(name)
        print(f"  [PASS] {name}: {msg}")
    except Exception as e:
        FAIL.append((name, e))
        print(f"  [FAIL] {name}: {type(e).__name__}: {e}")


def main():
    print(f"目标: {config.DB['host']}:{config.DB['port']} user={config.DB['user']} "
          f"db={config.DB['database']}\n")

    conn = None

    def t1():
        nonlocal conn
        conn = db.connect("admin")
        return "已连接"
    check("[1] pymysql 建立连接", t1)
    if conn is None:
        print("\n连不上，后面全跳过。排查顺序：\n"
              "  a) ./start.sh 是否成功（看 build/dev-instance/log/）\n"
              "  b) ss -lntp | grep 2881\n"
              "  c) 是否 pid 残留 -> 见 ensure.sh\n")
        return 1

    def t1b():
        with conn.cursor() as c:
            c.execute("SELECT DATABASE() AS d")
            cur_db = c.fetchone()["d"]
            if not cur_db:
                c.execute("CREATE DATABASE IF NOT EXISTS " + config.DB["database"])
                c.execute("USE " + config.DB["database"])
                conn.commit()
                return f"已创建并选中 {config.DB['database']}"
            return f"当前库 {cur_db}"
    check("[1b] 目标库存在并选中", t1b)

    def t2():
        with conn.cursor() as c:
            c.execute("SELECT VERSION() AS v, @@sql_mode AS m")
            r = c.fetchone()
            try:
                c.execute("SELECT DATABASE() AS d, "
                          "@@character_set_database AS cs, "
                          "@@max_allowed_packet AS mp, "
                          "@@transaction_isolation AS iso")
                env = c.fetchone()
            except Exception:                                 # noqa: BLE001
                env = {}
        info = (f"VERSION={r['v']} | sql_mode={r.get('m')} | "
                f"db={env.get('d')} charset={env.get('cs')} | "
                f"max_allowed_packet={env.get('mp')} | isolation={env.get('iso')}")
        print(f"       ^ 把这整行原样回传，方言差异都从这里判断")
        return info
    check("[2] MySQL 协议 / 版本 / 关键参数", t2)

    def t3():
        with conn.cursor() as c:
            c.execute("DROP TABLE IF EXISTS spike_vec_t")
            c.execute(f"CREATE TABLE spike_vec_t "
                      f"(id INT PRIMARY KEY, name VARCHAR(64), v VECTOR({DIM}) NOT NULL)")
            v = [0.0] * DIM
            v[0], v[1] = 1.0, 0.0
            c.execute("INSERT INTO spike_vec_t VALUES (%s,%s,%s)", (1, "a", vec_literal(v)))
            v2 = [0.0] * DIM
            v2[0], v2[7] = 0.9, 0.1
            c.execute("INSERT INTO spike_vec_t VALUES (%s,%s,%s)", (2, "b", vec_literal(v2)))
            conn.commit()
            c.execute("SELECT id, name, v FROM spike_vec_t ORDER BY id")
            rows = c.fetchall()
        n = len(db.parse_vec(rows[0]["v"]))
        assert n == DIM, f"取回维度 {n} != {DIM}"
        return f"写入2行，取回维度 {n}"
    check("[3] VECTOR 建表/写入/读回", t3)

    def t4():
        v = [0.0] * DIM
        v[0], v[1] = 1.0, 0.0
        d = f"cosine_distance(v, {vec_literal(v)})"
        with conn.cursor() as c:
            c.execute(f"SELECT id, name, ROUND({d},4) AS dist FROM spike_vec_t "
                      f"ORDER BY {d} LIMIT 5")
            rows = c.fetchall()
        assert rows and rows[0]["id"] == 1, f"最近邻应为 id=1，实际 {rows}"
        return f"精确检索排序正确，dist={[r['dist'] for r in rows]}"
    check("[4] 精确向量检索（基线）", t4)

    def t5():
        with conn.cursor() as c:
            try:
                c.execute("CREATE VECTOR INDEX vi_spike ON spike_vec_t(v) "
                          "WITH (distance=cosine, type=hnsw, m=16, ef_construction=200)")
                conn.commit()
                idx = "HNSW 索引创建成功"
            except Exception as e:
                conn.rollback()
                idx = f"索引创建失败(退化为精确扫描): {e}"
        v = [0.0] * DIM
        v[0], v[7] = 0.9, 0.1
        d = f"cosine_distance(v, {vec_literal(v)})"
        with conn.cursor() as c:
            c.execute(f"SELECT id, name, ROUND({d},4) AS dist FROM spike_vec_t "
                      f"ORDER BY {d} APPROXIMATE LIMIT 5")
            rows = c.fetchall()
        assert rows and rows[0]["id"] == 2, f"APPROXIMATE 最近邻应为 id=2，实际 {rows}"
        return f"{idx}; APPROXIMATE 检索正确 -> {[r['id'] for r in rows]}"
    check("[5] APPROXIMATE + HNSW 近似检索", t5)

    def t6():
        with conn.cursor() as c:
            c.execute("UPDATE spike_vec_t SET name='changed' WHERE id=1")
            conn.rollback()
            c.execute("SELECT name FROM spike_vec_t WHERE id=1")
            got = c.fetchone()["name"]
        assert got == "a", f"回滚失效，name={got}"
        return "BEGIN/ROLLBACK 生效，name 仍为 a"
    check("[6] 事务回滚", t6)

    def t7():
        with conn.cursor() as c:
            c.execute("DROP TABLE IF EXISTS spike_vec_t")
        conn.commit()
        return "清理完成"
    check("[7] 清理测试表", t7)
    conn.close()

    print(f"\n===== 结果：{len(PASS)} 通过 / {len(FAIL)} 失败 =====")
    for n, e in FAIL:
        print(f"  ✗ {n}\n    {type(e).__name__}: {e}")
    if not FAIL:
        print("  ✅ Spike1 全绿：可用 pymysql 替代 obclient，进入 W2。")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
