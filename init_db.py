# -*- coding: utf-8 -*-
"""
init_db.py —— 建库 / 导入 / 灌样例数据（可重复执行）

统一要求："提供测试数据和可重复的系统运行方法"。本脚本 + run.sh + README
就是这条的交付物。

用法：
    python init_db.py --fake-embed --limit 500     # 无模型时先跑通全流程
    python init_db.py                              # 真实向量化全量导入
    python init_db.py --reset                      # 删表重建（演示前清场）
    python init_db.py --hybrid                     # 额外建 IK 全文索引（B 档）

中期脚本 build_from_csv.py 的两个问题在此修掉：
    1) 逐行 INSERT -> executemany 批量插入（5 万册从 1 小时级降到分钟级）
    2) 无进度/无幂等 -> 分阶段提交 + --reset 可重跑
"""
import argparse
import io
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
import db
import embedder
from db import vec_literal

HERE = os.path.dirname(os.path.abspath(__file__))

# 飞桨数据集 #79571 的列名在不同版本里有出入，这里做多名字映射，
# 报告里"数据集字段缺失的 fallback 策略"就落在这两个表上。
COL_ALIASES = {
    "title":     ["title", "书名", "标题", "book_name", "name"],
    "author":    ["author", "作者", "著者", "authors"],
    "publisher": ["publisher", "出版社", "出版单位"],
    "summary":   ["summary", "简介", "内容简介", "desc", "description", "abstract"],
    "category":  ["category", "分类", "类别", "class", "label",
                  "中国图书分类号", "分类号"],
    "pub_year":  ["pub_year", "出版年", "年份", "year", "publish_year", "出版年月"],
    "isbn":      ["isbn", "ISBN", "书号"],
}


def _stable_hash(obj):
    """内置 hash() 带进程随机盐，两次运行会生成不同 ISBN 兜底值 -> 重复导入会翻倍。
    这里用 md5 保证同一本书在任何一次运行里得到同一个合成 ISBN。"""
    import hashlib
    if not isinstance(obj, (str, bytes)):
        obj = repr(obj)
    if isinstance(obj, str):
        obj = obj.encode("utf-8")
    return int(hashlib.md5(obj).hexdigest()[:12], 16)


def _norm(s):
    return re.sub(r"\s+", "", str(s or "")).lower()


def _pick(row, key):
    for alias in COL_ALIASES[key]:
        for col in row:
            if _norm(col) == _norm(alias):
                v = row[col]
                if v is not None and str(v).strip() not in ("", "nan", "None"):
                    return str(v).strip()
    return None


def read_csv(path):
    import csv as _csv
    rows = []
    with io.open(path, "r", encoding="utf-8-sig", newline="") as f:
        for rec in _csv.DictReader(f):
            rows.append(dict(rec))
    return rows


def split_statements(sql_text):
    """按 ; 切分 SQL，跳过注释行。schema.sql 里不含存储过程，够用。"""
    out, buf = [], []
    for line in sql_text.splitlines():
        s = line.strip()
        if s.startswith("--") or not s:
            continue
        buf.append(line)
        if s.endswith(";"):
            out.append("\n".join(buf).strip().rstrip(";").strip())
            buf = []
    if buf:
        out.append("\n".join(buf).strip())
    return [x for x in out if x]


def run_sql_file(conn, path, skip=()):
    text = io.open(path, "r", encoding="utf-8-sig").read()
    stmts = split_statements(text)
    done = []
    for st in stmts:
        head = st[:40].replace("\n", " ")
        if any(k.lower() in st.lower() for k in skip):
            print(f"  [skip] {head} ...")
            continue
        with conn.cursor() as cur:
            try:
                cur.execute(st)
                print(f"  [ok]   {head} ...")
                done.append(st)
            except Exception as e:
                print(f"  [FAIL] {head} ... -> {type(e).__name__}: {e}")
                raise
    conn.commit()
    return done

def reset(conn):
    print("[reset] 删除四张表 ...")
    with conn.cursor() as cur:
        for t in ("borrow_records", "books", "readers", "categories"):
            try:
                cur.execute(f"DROP TABLE IF EXISTS {t}")
                print(f"  dropped {t}")
            except Exception as e:
                print(f"  drop {t} 失败: {e}")
    conn.commit()


def ensure_database(conn):
    """建库并切库。必须在 --reset / preflight 之前调用：
    全新环境里 semantic_lab 还不存在，直接 USE 会报 1046/1049。"""
    dbn = config.DB["database"]
    with conn.cursor() as cur:
        cur.execute("SELECT DATABASE() AS d")
        row = cur.fetchone()
        cur_db = (list(row.values())[0] if isinstance(row, dict) else row[0]) if row else None
        if cur_db == dbn:
            print(f"[db] 已在使用 {dbn}")
            return
        cur.execute("CREATE DATABASE IF NOT EXISTS " + dbn)
        cur.execute("USE " + dbn)
    conn.commit()
    print(f"[db] 数据库 {dbn} 就绪")


def ensure_schema(conn, hybrid=False):
    print("[schema] 建库建表 ...")
    with conn.cursor() as cur:
        cur.execute("CREATE DATABASE IF NOT EXISTS " + config.DB["database"])
        cur.execute("USE " + config.DB["database"])
    conn.commit()
    run_sql_file(conn, os.path.join(HERE, "schema.sql"))
    if hybrid:
        print("[schema] B 档：建 IK 全文索引 ...")
        run_sql_file(conn, os.path.join(HERE, "schema_hybrid.sql"))


def load_categories(conn, books):
    """从图书数据里归并出类别表 —— 保证 categories 与 books 是真外键关联。"""
    names = sorted({b["category"] for b in books if b.get("category")})
    if not names:
        print("[categories] 数据集无类别字段，跳过")
        return {}
    rows = []
    mapping = {}
    for i, n in enumerate(names, 1):
        rows.append((i, n[:64]))
        mapping[n] = i          # 键用原始类别名，避免截断后 books 匹配不上
    with conn.cursor() as cur:
        cur.executemany("INSERT IGNORE INTO categories(id,name) VALUES (%s,%s)", rows)
    conn.commit()
    # 以数据库实际存下的行回填映射：唯一键/排序规则可能合并部分名称，
    # 若仍用"预分配 id"会指向未插入的类别，最终触发外键失败（1452）。
    with conn.cursor() as cur:
        cur.execute("SELECT id, name FROM categories")
        stored = {r["name"]: r["id"] for r in cur.fetchall()}
    mapping = {n: stored.get(n[:64]) for n in names if stored.get(n[:64])}
    print(f"[categories] 写入 {len(rows)} 个类别，实际可映射 {len(mapping)} 个")
    return mapping


def import_books(conn, records, cat_map, fake_embed, chunk=None, log_every=2000):
    """
    ★ 批量导入：encode 批量 + executemany 插入 + 分块提交。
      中期是逐行 INSERT，5 万册要 1 小时级；这里目标分钟级。
    """
    # 每行内联 512 维向量 ≈ 5KB，chunk=2000 会拼出 ~10MB 的单包 SQL，
    # 撞上 max_allowed_packet（SeekDB/OceanBase 常见默认 4~64MB）会报
    # packet too large。默认 200 ≈ 1MB/包，确认上限够大可用 SEEKDB_CHUNK 调回。
    chunk = int(chunk or os.environ.get("SEEKDB_CHUNK", "200"))
    log_every = max(log_every, chunk * 5)
    total = len(records)
    t0 = time.time()
    inserted = skipped = 0
    buf = []

    def flush():
        nonlocal buf, inserted
        if not buf:
            return
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT IGNORE INTO books
                     (title, author, publisher, category_id, pub_year, isbn,
                      summary, visibility, stock_total, stock_available,
                      embedding, embedding_status)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", buf)
            inserted += cur.rowcount if cur.rowcount > 0 else len(buf)
        conn.commit()
        buf = []

    for start in range(0, total, config.BATCH_SIZE):
        chunk_recs = records[start:start + config.BATCH_SIZE]
        texts, meta = [], []
        for r in chunk_recs:
            title = r["title"]
            # fallback 拼接：缺字段跳过，不填空（见 embedder.build_text）
            texts.append(embedder.build_text(title, r.get("author"),
                                             r.get("summary"), r.get("category")))
            meta.append(r)
        vecs = embedder.encode_safe(texts, fake=fake_embed)

        for r, v in zip(meta, vecs):
            isbn = r.get("isbn") or ("NO-ISBN-%012x" % (
                _stable_hash((r["title"], r.get("author") or "")) % 10**12))
            cat_id = cat_map.get(r.get("category"))
            stock = 1 + (_stable_hash(r["title"]) % 4)        # 样例库存 1~4 册（稳定可复现）
            buf.append((r["title"][:255], (r.get("author") or "")[:128] or None,
                        (r.get("publisher") or "")[:128] or None,
                        cat_id, r.get("pub_year"), isbn[:20], r.get("summary"),
                        "public", stock, stock, vec_literal(v), "done"))
            if len(buf) >= chunk:
                flush()
        done = min(start + config.BATCH_SIZE, total)
        if done % log_every < config.BATCH_SIZE or done == total:
            rate = done / max(1e-6, time.time() - t0)
            print(f"  [{done}/{total}] {rate:.0f} 条/秒, 已插入 {inserted}")

    flush()
    print(f"[books] 导入完成：{inserted} 册，耗时 {time.time()-t0:.1f}s")
    return inserted


def seed_readers(conn):
    import hashlib
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM readers")
        if cur.fetchone()["n"]:
            print("[readers] 已有读者数据，跳过灌种子")
            return
    rows = []
    for name, role, phone, maxb in config.SEED_ACCOUNTS:
        h = db.hash_pwd(config.SEED_DEFAULT_PWD)
        rows.append((name, phone, role, maxb, h))
    with conn.cursor() as cur:
        cur.executemany("""INSERT INTO readers(name, phone, role, max_borrow, pwd_hash)
                           VALUES (%s,%s,%s,%s,%s)""", rows)
    conn.commit()
    print(f"[readers] 写入 {len(rows)} 个演示账号，"
          f"默认口令 {config.SEED_DEFAULT_PWD}（管理员/读者各角色齐备）")


def seed_borrows(conn, n=12):
    """造几条借阅记录，其中故意留 1 条逾期，让统计看板有内容可展示。"""
    from datetime import date, timedelta
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM borrow_records")
        if cur.fetchone()["n"]:
            print("[borrow] 已有借阅数据，跳过")
            return
        cur.execute("""SELECT id, stock_available FROM books
                        WHERE stock_available > 0 ORDER BY id LIMIT %s""", (n,))
        books = cur.fetchall()
        cur.execute("SELECT reader_id FROM readers WHERE role='reader'")
        readers = [r["reader_id"] for r in cur.fetchall()]
    if not books or not readers:
        print("[borrow] 缺图书或读者，跳过")
        return

    rows = []
    today = date.today()
    for i, b in enumerate(books):
        rid = readers[i % len(readers)]
        back = (i % 3 == 2)
        overdue = (i == 3)
        bd = today - timedelta(days=10 + i)
        due = bd + timedelta(days=config.BORROW_DAYS)
        if overdue:
            due = today - timedelta(days=7)
            st = "overdue"
        elif back:
            st = "returned"
        else:
            st = "borrowed"
        rd = (bd + timedelta(days=20)) if back else None
        rows.append((b["id"], rid, bd, due, rd, st))

    with conn.cursor() as cur:
        cur.executemany("""INSERT INTO borrow_records
                             (book_id, reader_id, borrow_date, due_date,
                              return_date, status)
                           VALUES (%s,%s,%s,%s,%s,%s)""", rows)
        # 借出/逾期的书要把可借量扣到位，否则库存与记录不一致
        for b, r in zip(books, rows):
            if r[5] in ("borrowed", "overdue"):
                cur.execute("""UPDATE books SET stock_available =
                                 GREATEST(0, stock_available - 1) WHERE id=%s""",
                            (b["id"],))
    conn.commit()
    print(f"[borrow] 写入 {len(rows)} 条借阅样例（含 1 条逾期）")


def build_vector_index(conn):
    print("[index] 数据入库后创建 HNSW 向量索引 ...")
    with conn.cursor() as cur:
        try:
            cur.execute("""CREATE VECTOR INDEX IF NOT EXISTS vi_book ON books(embedding)
                            WITH (distance=cosine, type=hnsw,
                                  m=16, ef_construction=200)""")
            conn.commit()
            print("  [ok] vi_book 已创建")
        except Exception as e:
            conn.rollback()
            print(f"  [WARN] 向量索引创建失败：{type(e).__name__}: {e}")
            print("         检索将退化为精确全量扫描（功能正确但慢）。"
                  "报告里需如实说明，或先执行 spikes/spike1_pymysql.py 排查。")


# ------------------------------------------------------------------ 结构自检
V2_COLS = ("title", "isbn", "category_id", "visibility", "stock_total",
           "stock_available", "embedding", "embedding_status")


def preflight(conn):
    """
    中期 v1 的 books 表只有 id/title/author/publisher/category/embedding，
    期末代码要读 isbn / category_id / visibility / stock_* / embedding_status。
    不先探测的话，会一路跑到 executemany 才炸出一堆 Unknown column。
    返回 True 表示结构可用（或表还不存在），False 表示需要 --reset 或迁移。
    """
    with conn.cursor() as cur:
        try:
            cur.execute("SHOW TABLES LIKE 'books'")
            if not cur.fetchone():
                return True                       # 全新环境
        except Exception as e:
            print(f"[preflight] SHOW TABLES 不可用（{type(e).__name__}），跳过自检")
            return True
        cur.execute("SHOW COLUMNS FROM books")
        rows = cur.fetchall()
        cols = set()
        for r in rows:
            v = list(r.values())[0] if isinstance(r, dict) else r[0]
            cols.add(str(v))
        missing = [c for c in V2_COLS if c not in cols]
        try:
            cur.execute("SELECT COUNT(*) AS n FROM books")
            d = cur.fetchone()
            n = (list(d.values())[0] if isinstance(d, dict) else d[0])
        except Exception:
            n = -1
    if not missing:
        if n > 0:
            print(f"[preflight] 表结构可用，已有 {n} 行。"
                  f"再跑导入只会 INSERT IGNORE 追加，想直接跑测试用 --no-index 之外的 --quick（见 run.sh）")
        else:
            print("[preflight] 表已存在但为空，准备导入")
        return True
    print("[preflight][ERROR] 检测到旧版 books 表结构，缺列：" + ", ".join(missing))
    print(f"[preflight]        现有行数：{n if n >= 0 else '未知'}")
    print("[preflight]        新代码无法在旧表上运行。二选一：")
    print("[preflight]          A) python init_db.py --reset --csv <你的CSV>   推荐，重灌一次即可")
    print("[preflight]             （中期数据是公开数据集，重灌比 ALTER 安全：旧表没有 summary/isbn，")
    print("[preflight]               迁移脚本还得回填向量，收益只有几分钟）")
    print("[preflight]          B) 手工 ALTER TABLE books ADD COLUMN ... 逐列补齐后再跑")
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=None, help="图书 CSV 路径")
    ap.add_argument("--limit", type=int, default=config.DATA_SCALE_LIMIT)
    ap.add_argument("--fake-embed", action="store_true",
                    help="用确定性伪向量，仅验证管线，检索结果无意义")
    ap.add_argument("--reset", action="store_true", help="删表重建")
    ap.add_argument("--hybrid", action="store_true", help="B 档：建 IK 全文索引")
    ap.add_argument("--no-index", action="store_true", help="跳过向量索引（做对比实验用）")
    args = ap.parse_args()

    csv_path = args.csv
    if not csv_path:
        for c in config.BOOK_CSV_CANDIDATES:
            if c and os.path.exists(c):
                csv_path = c
                break
    if not csv_path:
        print("[FATAL] 找不到图书 CSV。请用 --csv 指定路径。\n"
              f"        已尝试：{config.BOOK_CSV_CANDIDATES}")
        return 2

    print(f"=== 初始化 SeekDB 图书馆系统 ===")
    print(f"CSV      : {csv_path}")
    print(f"向量化   : {'伪向量(仅测管线)' if args.fake_embed else config.EMBED_MODEL}")
    print(f"规模上限 : {args.limit} 册（系统定义上限 {config.DATA_SCALE_LIMIT}）")

    ok, info = db.ping()
    print(f"连接     : {'OK ' + str(info) if ok else 'FAIL ' + str(info)}")
    if not ok:
        print("[FATAL] 连不上 SeekDB。先跑 spikes/spike1_pymysql.py，"
              "确认服务已 start.sh 且 2881 端口可达。")
        return 3

    conn = db.connect("admin")
    try:
        ensure_database(conn)          # 建库 + USE，必须最早执行
        if args.reset:
            reset(conn)
        elif not preflight(conn):
            return 4
        ensure_schema(conn, hybrid=args.hybrid)

        raw = read_csv(csv_path)
        print(f"[csv] 读到 {len(raw)} 行原始记录")
        recs = []
        for r in raw:
            t = _pick(r, "title")
            if not t:
                continue
            yr = _pick(r, "pub_year")
            recs.append({
                "title": t,
                "author": _pick(r, "author"),
                "publisher": _pick(r, "publisher"),
                "summary": _pick(r, "summary"),
                "category": _pick(r, "category"),
                "pub_year": int(re.search(r"\d{4}", yr).group()) if yr and re.search(r"\d{4}", yr) else None,
                "isbn": _pick(r, "isbn"),
            })
            if len(recs) >= args.limit:
                break
        print(f"[csv] 有效记录 {len(recs)} 条（已按标题非空过滤）")

        cat_map = load_categories(conn, recs)
        import_books(conn, recs, cat_map, args.fake_embed)
        if not args.no_index:
            build_vector_index(conn)
        seed_readers(conn)
        seed_borrows(conn)

        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM books")
            print(f"\n=== 完成。books={cur.fetchone()['n']} 册 ===")
            cur.execute("SELECT COUNT(*) AS n FROM books WHERE embedding_status='done'")
            print(f"      向量就绪 {cur.fetchone()['n']} 条")
        print("下一步：python app.py  然后浏览器打开 http://127.0.0.1:8000")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
