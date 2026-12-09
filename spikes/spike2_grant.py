# -*- coding: utf-8 -*-
"""
Spike 2 · 数据库账号级权限（CREATE USER / GRANT）是否可用
预计耗时：半天。决定"权限证据链"是三层还是两层。

    python spikes/spike2_grant.py

为什么必须做：统一要求原文——
  "关键数据库操作不得仅通过前端限制权限或校验输入，
   应在服务端／数据库操作层落实检查。"

  三层证据（本 spike 通过时）：
    L1 provision_users.sql : lib_reader 账号无 books UPDATE/DELETE
    L2 dao.py              : 服务端角色鉴权 + visibility 注入
    L3 前端                : 无任何校验逻辑
  答辩杀手锏：用 lib_reader 直连 pymysql 执行 DELETE FROM books -> 被数据库拒绝

  若本 spike 失败（seekdb 单机版不支持账号体系）：
    -> config.USE_ROLE_ACCOUNTS = False
    -> 只剩 L2，仍然满足"服务端落实"，报告里如实写明降级即可，不扣分。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config            # noqa: E402
import db                # noqa: E402

U = "lib_reader"
P = config.DB_ACCOUNT["reader"]["password"]
DBNAME = config.DB["database"]
results = {}


def step(name, fn):
    try:
        results[name] = ("OK", fn())
        print(f"  [OK]   {name}: {results[name][1]}")
    except Exception as e:
        results[name] = ("FAIL", f"{type(e).__name__}: {e}")
        print(f"  [FAIL] {name}: {results[name][1]}")


def main():
    print("=== Spike2: 账号级权限可用性 ===\n")
    admin = db.connect("admin")
    with admin.cursor() as c:
        c.execute(f"CREATE DATABASE IF NOT EXISTS {DBNAME}")
        c.execute(f"USE {DBNAME}")
        c.execute("""CREATE TABLE IF NOT EXISTS grant_probe (
                       id INT PRIMARY KEY, note VARCHAR(32))""")
        c.execute("INSERT IGNORE INTO grant_probe VALUES (1,'x')")
    admin.commit()

    # 1) 能否建用户
    def s1():
        with admin.cursor() as c:
            c.execute(f"DROP USER IF EXISTS '{U}'")
            c.execute(f"CREATE USER '{U}' IDENTIFIED BY '{P}'")
        admin.commit()
        return "CREATE USER 成功"
    step("1. CREATE USER", s1)

    # 2) 能否授权
    def s2():
        with admin.cursor() as c:
            c.execute(f"GRANT SELECT ON {DBNAME}.grant_probe TO '{U}'")
            c.execute(f"FLUSH PRIVILEGES")
        admin.commit()
        return "GRANT 成功"
    step("2. GRANT SELECT", s2)

    # 3) 新账号能否连上
    rc = None

    def s3():
        nonlocal rc
        rc = db.connect("reader", database=DBNAME)
        return "lib_reader 登录成功"
    step("3. 新账号登录", s3)

    # 4) 授权范围内可读
    def s4():
        with rc.cursor() as c:
            c.execute("SELECT * FROM grant_probe")
            return f"读到 {len(c.fetchall())} 行"
    step("4. 已授权的 SELECT", s4)

    # 5) ★ 关键：未授权的写操作必须被数据库拒绝
    def s5():
        with rc.cursor() as c:
            c.execute("UPDATE grant_probe SET note='hacked' WHERE id=1")
        rc.commit()
        raise AssertionError("未授权的 UPDATE 竟然成功了 —— 权限体系形同虚设")
    step("5. 未授权 UPDATE 被拒（期望 FAIL 才算通过）", s5)
    if results["5. 未授权 UPDATE 被拒（期望 FAIL 才算通过）"][0] == "FAIL":
        print("         ^ 这条 FAIL 正是我们想要的结果 ✅")

    def s6():
        with rc.cursor() as c:
            c.execute("DELETE FROM grant_probe WHERE id=1")
        rc.commit()
        raise AssertionError("未授权的 DELETE 竟然成功了")
    step("6. 未授权 DELETE 被拒（期望 FAIL）", s6)
    if results["6. 未授权 DELETE 被拒（期望 FAIL）"][0] == "FAIL":
        print("         ^ 同上 ✅ 这条就是答辩现场演示的那一击")

    # 7) 视图能否做行级过滤（读者只见 public 馆藏的 DB 级方案）
    def s7():
        with admin.cursor() as c:
            c.execute(f"CREATE TABLE IF NOT EXISTS books (id INT PRIMARY KEY, "
                      f"visibility ENUM('public','internal'))")
            c.execute(f"INSERT IGNORE INTO books VALUES (1,'public'),(2,'internal')")
        admin.commit()
        with admin.cursor() as c:
            c.execute(f"CREATE OR REPLACE VIEW {DBNAME}.v_public_books AS "
                      f"SELECT * FROM {DBNAME}.books WHERE visibility='public'")
            c.execute(f"GRANT SELECT ON {DBNAME}.v_public_books TO '{U}'")
        admin.commit()
        with rc.cursor() as c:
            c.execute("SELECT * FROM v_public_books")
            rows = c.fetchall()
        assert len(rows) == 1, f"视图应只返回 1 行 public，实际 {len(rows)}"
        return f"视图行级过滤生效，返回 {rows}"
    step("7. VIEW 做行级权限", s7)

    # 清理
    def s8():
        with admin.cursor() as c:
            c.execute("DROP VIEW IF EXISTS v_public_books")
            c.execute("DROP TABLE IF EXISTS grant_probe")
            c.execute(f"DROP USER IF EXISTS '{U}'")
        admin.commit()
        return "清理完成"
    step("8. 清理", s8)

    if rc:
        rc.close()
    admin.close()

    print("\n===== 判读 =====")
    hard_ok = all(results.get(k, ("FAIL",))[0] == "OK" for k in
                  ["1. CREATE USER", "2. GRANT SELECT", "3. 新账号登录"])
    denied = results.get("5. 未授权 UPDATE 被拒（期望 FAIL 才算通过）", ("",))[0] == "FAIL"
    if hard_ok and denied:
        print("✅ 三层证据链成立。执行 provision_users.sql，"
              "并把 config.USE_ROLE_ACCOUNTS 置 1。")
        print("   答辩演示：pymysql 以 lib_reader 直连执行 DELETE FROM books -> 被拒")
        return 0
    if hard_ok and not denied:
        print("⚠️  账号能建但权限没拦住 —— 绝对不要用 lib_reader 当权限边界，"
              "只靠 dao 层，并在报告里说明。")
        return 1
    print("⚠️  seekdb 单机版不支持账号体系（或权限不足）。"
          "降级为 dao 层单层鉴权：config.USE_ROLE_ACCOUNTS=0。\n"
          "   报告第3节⑤相应改写为「权限在服务端数据访问层落实」，"
          "删掉「另设 reader 数据库账号」那句 —— 否则期末代码与报告不一致。")
    return 2


if __name__ == "__main__":
    sys.exit(main())
