# -*- coding: utf-8 -*-
"""
Spike 3 · 全文索引中文分词（IK / jieba）是否可用
预计耗时：半天。决定你们是 C 档还是 B 档。

    python spikes/spike3_ik.py

背景：官方文档确认 SeekDB 全文索引支持 IK、jieba 分词器，
      多列全文索引要求各列字符集一致（schema.sql 已统一 utf8mb4）。
      全文检索**不是**统一要求的必做项，所以它失败不影响 C 档达标。

判读：
  通过 -> 上 B 档：加"向量 vs 全文 vs LIKE 三方对比实验"，报告更好看
  失败 -> 稳 C 档：只做语义检索，别在报告里承诺全文
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config            # noqa: E402
import db                # noqa: E402

TABLE = "ft_probe"
DBNAME = config.DB["database"]


def main():
    print("=== Spike3: 中文全文索引 ===\n")
    conn = db.connect("admin")
    with conn.cursor() as c:
        c.execute(f"CREATE DATABASE IF NOT EXISTS {DBNAME}")
        c.execute(f"USE {DBNAME}")
        c.execute(f"DROP TABLE IF EXISTS {TABLE}")
        c.execute(f"""CREATE TABLE {TABLE} (
            id INT PRIMARY KEY,
            title   VARCHAR(255) NOT NULL,
            summary TEXT,
            FULLTEXT INDEX ft_probe (title, summary)
        ) DEFAULT CHARSET = utf8mb4""")
    conn.commit()
    print("  [ok] 建表（不带 WITH PARSER）成功")

    rows = [
        (1, "万历十五年", "明朝财政改革与官僚制度的经典著作，黄仁宇著"),
        (2, "显微镜下的大明", "六个明代基层财政案件，张宏杰推荐"),
        (3, "三体", "刘慈欣科幻，讲述地球文明与三体文明的接触"),
        (4, "明朝那些事儿", "明朝历史的通俗读物，当年明月著"),
        (5, "国富论", "亚当斯密论述财政与国民财富的性质"),
    ]
    with conn.cursor() as c:
        c.executemany(f"INSERT INTO {TABLE} VALUES (%s,%s,%s)", rows)
    conn.commit()

    q = "明朝财政改革"
    print(f"\n  痛点 Query: 「{q}」")
    with conn.cursor() as c:
        c.execute(f"SELECT id,title FROM {TABLE} WHERE title LIKE %s OR summary LIKE %s",
                  (f"%{q}%", f"%{q}%"))
        like = c.fetchall()
    print(f"  LIKE 命中 {len(like)} 条 -> {[r['title'] for r in like]}")
    print("  （预期 0 条：没有任何一条记录里连续出现这六个字。这就是报告第2节的痛点）")

    ok_parser = None
    for parser in ("IK", "jieba", None):
        try:
            with conn.cursor() as c:
                c.execute(f"DROP INDEX ft_probe ON {TABLE}")
                if parser:
                    c.execute(f"CREATE FULLTEXT INDEX ft_probe ON {TABLE}(title, summary) "
                              f"WITH PARSER {parser}")
                else:
                    c.execute(f"CREATE FULLTEXT INDEX ft_probe ON {TABLE}(title, summary)")
            conn.commit()
        except Exception as e:
            conn.rollback()
            print(f"  [FAIL] 分词器 {parser}: {type(e).__name__}: {e}")
            continue

        try:
            with conn.cursor() as c:
                c.execute(f"""SELECT id, title,
                                MATCH(title, summary) AGAINST(%s IN NATURAL LANGUAGE MODE) AS score
                              FROM {TABLE}
                              WHERE MATCH(title, summary) AGAINST(%s IN NATURAL LANGUAGE MODE)
                              ORDER BY score DESC""", (q, q))
                hits = c.fetchall()
        except Exception as e:
            print(f"  [FAIL] {parser} 建索引成功但 MATCH 查询失败: {e}")
            continue

        print(f"  [{'OK' if hits else 'EMPTY'}] 分词器 {parser}: 命中 {len(hits)} 条 "
              f"-> {[(r['title'], float(r['score'])) for r in hits]}")
        if hits and ok_parser is None:
            ok_parser = parser

    print("\n===== 判读 =====")
    with conn.cursor() as c:
        c.execute(f"DROP TABLE IF EXISTS {TABLE}")
    conn.commit()
    conn.close()

    if ok_parser:
        print(f"✅ 中文全文检索可用（分词器 {ok_parser}）。建议上 B 档：")
        print("   1) 执行 schema_hybrid.sql 建 ft_book")
        print("   2) 报告里加「LIKE / 全文 / 语义」三方对比表")
        print("   ⚠ 注意：阶段性报告里写的是「计划扩展全文检索对比实验」，"
              "措辞要保持这个弹性，别写成必做。")
        return 0
    print("⚠️  中文全文检索不可用。稳在 C 档即可，全部必做项已覆盖。")
    print("   同时确认阶段性报告里**没有**承诺混合检索 —— 本版草稿已改为"
          "「计划扩展」，安全。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
