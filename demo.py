# -*- coding: utf-8 -*-
"""
demo.py —— 答辩取证脚本（一条命令产出报告第 2/4 节需要的数字）

    python demo.py                          # 默认跑痛点 Query 三方对比
    python demo.py -q "有没有讲明朝财政改革的" --top 5
    python demo.py --suite queries.txt      # 批量跑一组 Query，结果写 tests/out/demo_result.json

⚠ 报告数据必须用真实模型跑（本脚本默认走 encode()）。
  想在没有模型/网络的机器上只验证管线，加 --fake-embed，
  但它出来的相似度不可写进报告。
"""
import argparse
import io
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config                                        # noqa: E402
import db                                            # noqa: E402
from dao import Actor, LibraryDAO                    # noqa: E402

PAIN_QUERIES = [
    "讲讲明朝财政改革的书籍",
    "适合入门学习的编程书",
    "关于人际关系与沟通的书",
    "我想了解人工智能的历史",
]


def line(ch="=", n=74):
    print(ch * n)


def run_one(dao_obj, q, top_k, fake):
    out = {"query": q}
    t0 = time.perf_counter()
    out["like_hits"] = dao_obj.like_search(q, top_k)
    out["like_ms"] = round((time.perf_counter() - t0) * 1000, 1)

    t0 = time.perf_counter()
    try:
        out["semantic"] = dao_obj.semantic_search(q, top_k, fake_embed=fake)
    except Exception as e:                            # noqa: BLE001
        out["semantic_error"] = f"{type(e).__name__}: {e}"
        out["semantic"] = []
    out["semantic_ms"] = round((time.perf_counter() - t0) * 1000, 1)

    if config.HYBRID_ENABLED:
        try:
            out["keyword"] = dao_obj.keyword_search(q, top_k)
        except db.LibError as e:
            out["keyword_error"] = str(e)
            out["keyword"] = []
    else:
        out["keyword"] = None
    return out


def show(res):
    line()
    print(f"Query: {res['query']}")
    line("-")
    print(f"[对照组 LIKE 精确匹配] {len(res['like_hits'])} 条命中  ({res['like_ms']} ms)")
    for r in res["like_hits"][:3]:
        print(f"    - 《{r['title']}》 {r.get('author') or ''}")
    if not res["like_hits"]:
        print("    （零命中 —— 这就是中期报告里定义的痛点）")
    sem = res.get("semantic") or []
    print(f"[实验组 语义检索]      {len(sem)} 条命中  ({res['semantic_ms']} ms)")
    if res.get("semantic_error"):
        print(f"    ERROR {res['semantic_error']}")
    for r in sem[:5]:
        print(f"    - 《{r['title']}》 {(r.get('author') or ''):<12} "
              f"相似度 {r['similarity']}  可借 {r['stock_available']}/{r['stock_total']}")
    if res.get("keyword") is not None:
        print(f"[扩展 全文检索(B档)]   {len(res['keyword'])} 条命中")
        for r in res["keyword"][:3]:
            print(f"    - 《{r['title']}》 score={r.get('score')}")
    line()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-q", "--query", default=None, help="单条 Query")
    ap.add_argument("--suite", default=None, help="每行一条 Query 的文件")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--fake-embed", action="store_true", help="伪向量，只验管线")
    ap.add_argument("--json", default=None, help="结果输出路径")
    args = ap.parse_args()

    ok, info = db.ping()
    line()
    print(f"SeekDB 连接: {'OK ' + str(info) if ok else 'FAIL ' + str(info)}")
    if not ok:
        print("连不上库。WSL 里确认实例已启动，或先跑 spikes/spike1_pymysql.py")
        return 3
    print(f"向量化模式  : {'伪向量(不可写入报告)' if args.fake_embed else config.EMBED_MODEL}")
    print(f"全文检索    : {'开(B档)' if config.HYBRID_ENABLED else '关(C档)'}")

    if args.suite:
        queries = [x.strip() for x in io.open(args.suite, encoding="utf-8") if x.strip()]
    elif args.query:
        queries = [args.query]
    else:
        queries = PAIN_QUERIES

    actor = Actor(reader_id=1, name="演示管理员", role="admin")
    results = []
    with LibraryDAO(actor) as d:
        for q in queries:
            r = run_one(d, q, args.top, args.fake_embed)
            results.append(r)
            show(r)

        try:
            st = d.stats_summary()
            print("馆藏统计:", st)
        except db.LibError as e:
            print("统计失败:", e)

    out = args.json or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "tests", "out", "demo_result.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with io.open(out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
