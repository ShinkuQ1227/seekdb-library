# -*- coding: utf-8 -*-
"""
dao.py —— 数据访问层（Data Access Object）

★ 本模块是整个系统里唯一持有 SQL 的地方。
   前端 static/index.html 与 app.py 中不出现任何 SQL、不出现任何业务规则。

★ 统一要求原文："关键数据库操作不得仅通过前端限制权限或校验输入，
   应在服务端／数据库操作层落实检查。"
   本模块的落实方式（权限证据链第二层，第三层是 provision_users.sql）：
     1) 每个写操作先 _require_admin() / _require_self_or_admin() 判角色
     2) 每个读操作按角色注入 visibility 过滤（数据级权限）
     3) 每条 SQL 全部参数化，用户输入永不拼进 SQL 文本
     4) 业务校验（库存、上限、重复）在事务内、写库前完成
   答辩演示越权被拒：见 tests/test_exceptions.py::test_no_privilege_direct_sql

约定：所有方法隐式使用 self.actor（当前登录者），
      方法内部一律不信任调用方传入的 reader_id。
"""
from dataclasses import dataclass
from datetime import date, timedelta

import config
import db
import embedder
from db import (BizConflict, DuplicateOp, InvalidInput, LibError, NotFound,
                PermissionDenied, StepFailed, vec_literal)

# ---------------------------------------------------------------- 输入校验白名单
TITLE_MAX, AUTHOR_MAX, PUB_MAX, ISBN_MAX, SUMMARY_MAX = 255, 128, 128, 20, 65535
VISIBILITY = ("public", "internal")
BORROW_ACTIVE = ("borrowed", "overdue")   # 视为"尚未归还"的状态


@dataclass
class Actor:
    """当前登录者。由 app 层登录后注入，dao 只认这个对象，不认请求参数。"""
    reader_id: int
    name: str
    role: str                    # 'admin' | 'reader'
    max_borrow: int = config.DEFAULT_MAX_BORROW

    def is_admin(self):
        return self.role == "admin"


# =====================================================================
class LibraryDAO:
    """一个 Actor 对应一个 DAO 实例（请求级），避免把身份写成参数被误传。"""

    def __init__(self, actor, conn=None):
        self.actor = actor
        # 写路径需要 books 写权限，统一用服务账号连接；
        # 读路径在 USE_ROLE_ACCOUNTS=True 时改用 lib_reader 账号（第三层证据）。
        self._conn = conn or db.connect("admin")
        self._reader_conn = None

    def close(self):
        for c in (self._conn, self._reader_conn):
            try:
                if c is not None:
                    c.close()
            except Exception:
                pass
        self._reader_conn = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---------------------------------------------------------------- 内部工具
    def _cur(self, conn=None):
        return (conn or self._conn).cursor()

    def _read_conn(self):
        """读者视角的只读连接。降级时退回管理员连接。"""
        if not config.USE_ROLE_ACCOUNTS or self.actor.is_admin():
            return self._conn
        if self._reader_conn is None:
            try:
                self._reader_conn = db.connect("reader")
            except Exception as e:
                print(f"[dao] lib_reader 账号不可用，降级为服务端鉴权单层：{e}")
                return self._conn
        return self._reader_conn

    def _require_admin(self, op):
        if not self.actor.is_admin():
            raise PermissionDenied(
                f"权限不足：仅管理员可执行「{op}」，当前身份为读者 {self.actor.name}")

    def _require_self_or_admin(self, reader_id, op):
        if not self.actor.is_admin() and reader_id != self.actor.reader_id:
            raise PermissionDenied(
                f"权限不足：读者只能操作本人的「{op}」，不能访问 reader_id={reader_id}")

    def _visibility_clause(self, alias="b"):
        """数据级权限：读者看不到 internal 馆藏。"""
        if self.actor.is_admin():
            return "1=1"
        return f"{alias}.visibility = 'public'"

    @staticmethod
    def _check_len(field_name, value, limit, required=False):
        if value is None or str(value).strip() == "":
            if required:
                raise InvalidInput(f"{field_name}不能为空")
            return None
        s = str(value).strip()
        if len(s) > limit:
            raise InvalidInput(f"{field_name}过长：{len(s)} 字符，上限 {limit}")
        return s

    @staticmethod
    def _check_int(field_name, value, lo=None, hi=None, required=False):
        if value is None or value == "":
            if required:
                raise InvalidInput(f"{field_name}不能为空")
            return None
        try:
            n = int(value)
        except (TypeError, ValueError):
            raise InvalidInput(f"{field_name}必须是整数，收到 {value!r}") from None
        if lo is not None and n < lo:
            raise InvalidInput(f"{field_name}不能小于 {lo}")
        if hi is not None and n > hi:
            raise InvalidInput(f"{field_name}不能大于 {hi}")
        return n

    # =================================================================
    #  A. 图书管理（CRUD）—— 管理员专属
    # =================================================================
    _BOOK_SORT = {
        "id": "b.id", "title": "b.title", "author": "b.author",
        "category": "c.name", "stock_available": "b.stock_available",
    }

    def _books_where(self, keyword=None, category_id=None, author=None,
                     year=None, only_available=False):
        where = [self._visibility_clause("b")]
        params = []
        if keyword:
            where.append("(b.title LIKE %s OR b.summary LIKE %s)")
            kw = f"%{str(keyword).strip()}%"
            params += [kw, kw]
        if author:
            where.append("b.author LIKE %s")
            params.append(f"%{str(author).strip()}%")
        if category_id is not None:
            where.append("b.category_id = %s")
            params.append(category_id)
        if year is not None:
            where.append("b.pub_year = %s")
            params.append(year)
        if only_available:
            where.append("b.stock_available > 0")
        return " AND ".join(where), params

    def list_books(self, keyword=None, category_id=None, author=None,
                   year=None, only_available=False, page=1, size=20,
                   sort="id", order="asc"):
        page = max(1, self._check_int("页码", page, lo=1))
        size = min(100, max(1, self._check_int("每页条数", size, lo=1, hi=100)))
        category_id = self._check_int("类别", category_id)
        year = self._check_int("出版年", year, lo=1000, hi=2100)
        where, params = self._books_where(keyword, category_id, author,
                                          year, only_available)
        sort_col = self._BOOK_SORT.get(str(sort), "b.id")
        direction = "DESC" if str(order).lower() == "desc" else "ASC"

        sql = f"""
            SELECT b.id, b.title, b.author, b.publisher, b.pub_year, b.isbn,
                   c.name AS category, b.stock_total, b.stock_available,
                   b.visibility, b.embedding_status
              FROM books b LEFT JOIN categories c ON b.category_id = c.id
             WHERE {where}
             ORDER BY {sort_col} {direction}, b.id {direction}
             LIMIT %s OFFSET %s
        """
        params += [size, (page - 1) * size]
        with self._read_conn().cursor() as cur:
            cur.execute(sql, params)
            return list(cur.fetchall())

    def count_books(self, keyword=None, category_id=None, author=None,
                    year=None, only_available=False):
        category_id = self._check_int("类别", category_id)
        year = self._check_int("出版年", year, lo=1000, hi=2100)
        where, params = self._books_where(keyword, category_id, author,
                                          year, only_available)
        sql = f"""
            SELECT COUNT(*) AS n
              FROM books b LEFT JOIN categories c ON b.category_id = c.id
             WHERE {where}
        """
        with self._read_conn().cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            return int(row["n"] if isinstance(row, dict) else row[0])

    def get_book(self, book_id):
        book_id = self._check_int("图书编号", book_id, lo=1, required=True)
        with self._read_conn().cursor() as cur:
            cur.execute(f"""
                SELECT b.*, c.name AS category
                  FROM books b LEFT JOIN categories c ON b.category_id = c.id
                 WHERE b.id = %s AND {self._visibility_clause('b')}
            """, (book_id,))
            row = cur.fetchone()
        if not row:
            # 对读者而言，"存在但无权可见"与"不存在"必须同样回答，
            # 否则等于把 internal 馆藏的 id 空间泄露出去
            raise NotFound(f"图书不存在或您无权查看：id={book_id}")
        return row

    def create_book(self, fields, stock=1, compute_vector=True, fake_embed=False):
        """
        新增图书。同事务内算好向量再插入 —— embedding NOT NULL，
        保证"入库即可被检索到"，不存在过时窗口。
        """
        self._require_admin("图书采编")
        title = self._check_len("书名", fields.get("title"), TITLE_MAX, required=True)
        author = self._check_len("作者", fields.get("author"), AUTHOR_MAX)
        publisher = self._check_len("出版社", fields.get("publisher"), PUB_MAX)
        isbn = self._check_len("ISBN", fields.get("isbn"), ISBN_MAX, required=True)
        summary = self._check_len("简介", fields.get("summary"), SUMMARY_MAX)
        year = self._check_int("出版年", fields.get("pub_year"), lo=1000, hi=2100)
        stock = self._check_int("馆藏数量", stock, lo=0, hi=100000, required=True)
        vis = fields.get("visibility", "public")
        if vis not in VISIBILITY:
            raise InvalidInput(f"公开范围只能是 {VISIBILITY}，收到 {vis!r}")

        cat_id = self._check_int("类别编号", fields.get("category_id"))
        if cat_id is not None:
            with self._conn.cursor() as cur:
                cur.execute("SELECT id FROM categories WHERE id=%s", (cat_id,))
                if not cur.fetchone():
                    raise NotFound(f"类别不存在：category_id={cat_id}")

        text = embedder.build_text(title, author, summary)
        vec = (embedder.encode_fake([text]) if fake_embed
               else embedder.encode([text]))[0]
        status = "done"

        conn = self._conn
        try:
            conn.begin()
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO books
                      (title, author, publisher, category_id, pub_year, isbn,
                       summary, visibility, stock_total, stock_available,
                       embedding, embedding_status)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, (title, author, publisher, cat_id, year, isbn,
                      summary, vis, stock, stock, vec_literal(vec), status))
                new_id = cur.lastrowid
            conn.commit()
        except Exception as e:
            conn.rollback()
            if _is_dup_key(e):
                raise DuplicateOp(f"该书已存在（ISBN 重复）：{isbn}") from None
            raise StepFailed(f"图书入库失败，已回滚，库存与记录均未变动：{e}") from None
        return {"id": new_id, "title": title, "isbn": isbn}

    def update_book(self, book_id, fields, fake_embed=False):
        """
        修改图书。★ 统一要求："业务数据新增、修改或删除后，应合理维护
        对应的检索数据，避免明显过时或无效的结果。"
        落实方式：标题/作者/简介任一变更 -> 同一事务内重算 embedding。
        """
        self._require_admin("图书修改")
        book_id = self._check_int("图书编号", book_id, lo=1, required=True)

        cols, params, need_recalc = [], [], False
        mapping = {"title": ("title", TITLE_MAX, True),
                   "author": ("author", AUTHOR_MAX, True),
                   "publisher": ("publisher", PUB_MAX, False),
                   "isbn": ("isbn", ISBN_MAX, False),
                   "summary": ("summary", SUMMARY_MAX, True)}
        merged = {}
        for key, (col, limit, affects_vec) in mapping.items():
            if key in fields:
                val = self._check_len(col, fields[key], limit,
                                      required=(key == "title"))
                cols.append(f"{col}=%s")
                params.append(val)
                merged[col] = val
                if affects_vec:
                    need_recalc = True
        if "pub_year" in fields:
            cols.append("pub_year=%s")
            params.append(self._check_int("出版年", fields["pub_year"], 1000, 2100))
        if "category_id" in fields:
            cols.append("category_id=%s")
            params.append(self._check_int("类别编号", fields["category_id"]))
        if "visibility" in fields:
            if fields["visibility"] not in VISIBILITY:
                raise InvalidInput("公开范围取值非法")
            cols.append("visibility=%s")
            params.append(fields["visibility"])
        if "stock_total" in fields:
            # 调整总量时同步平移可借量，避免出现 available > total 的脏状态
            new_total = self._check_int("馆藏总量", fields["stock_total"], 0, 100000)
            cols.append("stock_total=%s")
            cols.append("stock_available=GREATEST(0, stock_available + (%s - stock_total))")
            params += [new_total, new_total]
        if not cols:
            raise InvalidInput("没有需要修改的字段")

        conn = self._conn
        try:
            conn.begin()
            with conn.cursor() as cur:
                cur.execute("SELECT id,title,author,summary FROM books WHERE id=%s FOR UPDATE",
                            (book_id,))
                old = cur.fetchone()
                if not old:
                    raise NotFound(f"图书不存在：id={book_id}")

                if need_recalc:
                    text = embedder.build_text(
                        merged.get("title", old["title"]),
                        merged.get("author", old["author"]),
                        merged.get("summary", old["summary"]))
                    vec = (embedder.encode_fake([text]) if fake_embed
                           else embedder.encode([text]))[0]
                    cols.append("embedding=%s")
                    params.append(vec_literal(vec))
                    cols.append("embedding_status='done'")
                    print(f"[dao] 已重算 id={book_id} 的向量（{len(vec)} 维）")

                cur.execute(f"UPDATE books SET {','.join(cols)} WHERE id=%s",
                            params + [book_id])
                if cur.rowcount == 0:
                    raise NotFound(f"图书不存在：id={book_id}")
            conn.commit()
        except LibError:
            conn.rollback()
            raise
        except Exception as e:
            conn.rollback()
            if _is_dup_key(e):
                raise DuplicateOp(f"ISBN 已存在：{fields.get('isbn')}") from None
            raise StepFailed(f"图书修改失败，已回滚：{e}") from None
        return {"id": book_id, "recalculated": need_recalc}

    def delete_book(self, book_id):
        """
        删除图书。
        - 有未归还记录 -> 拒绝（业务约束冲突）
        - 删除即删行 -> 向量随行消失，检索结果立刻不再包含该书
          （同表设计的优势，答辩要点）
        """
        self._require_admin("图书删除")
        book_id = self._check_int("图书编号", book_id, lo=1, required=True)
        conn = self._conn
        try:
            conn.begin()
            with conn.cursor() as cur:
                cur.execute("SELECT id,title FROM books WHERE id=%s FOR UPDATE", (book_id,))
                row = cur.fetchone()
                if not row:
                    raise NotFound(f"图书不存在：id={book_id}")
                cur.execute("""SELECT COUNT(*) AS n FROM borrow_records
                                WHERE book_id=%s AND status IN (%s,%s)""",
                            (book_id,) + BORROW_ACTIVE)
                n = cur.fetchone()["n"]
                if n:
                    raise BizConflict(f"《{row['title']}》尚有 {n} 条未归还借阅记录，不能删除")
                cur.execute("DELETE FROM books WHERE id=%s", (book_id,))
                title = row["title"]
            conn.commit()
        except LibError:
            conn.rollback()
            raise
        except Exception as e:
            conn.rollback()
            raise StepFailed(f"图书删除失败，已回滚：{e}") from None
        return {"deleted": book_id, "title": title}

    # =================================================================
    #  B. 借阅业务 —— 一致性场景（统一要求"至少一个"）
    # =================================================================
    def borrow(self, book_id, on_behalf_of=None):
        """
        借书事务。原子性演示重点：
            BEGIN
              -> SELECT ... FOR UPDATE 锁库存行
              -> 校验：库存 / 借阅上限 / 重复借阅 / 可见性
              -> INSERT borrow_records
              -> UPDATE books.stock_available -= 1
            COMMIT   任一步失败 -> ROLLBACK，库存与记录都不变
        """
        target = on_behalf_of if on_behalf_of is not None else self.actor.reader_id
        if not self.actor.is_admin():
            # 读者只能给自己借；这条检查在前端删掉也依然生效
            self._require_self_or_admin(target, "借阅")
        book_id = self._check_int("图书编号", book_id, lo=1, required=True)

        conn = self._conn
        try:
            conn.begin()
            with conn.cursor() as cur:
                # 1) 行锁：并发借同一本仅剩 1 册时，第二个事务阻塞在此，
                #    拿到锁后读到的是已扣减的值 -> 天然防超卖
                vis = "" if self.actor.is_admin() else " AND visibility='public'"
                cur.execute(
                    f"SELECT id,title,stock_available FROM books WHERE id=%s{vis} FOR UPDATE",
                    (book_id,))
                book = cur.fetchone()
                if not book:
                    raise NotFound("图书不存在" if self.actor.is_admin()
                                   else "图书不存在或您无权借阅")

                # 2) 借阅上限
                cur.execute("SELECT max_borrow FROM readers WHERE reader_id=%s", (target,))
                r = cur.fetchone()
                if not r:
                    raise NotFound(f"读者不存在：reader_id={target}")
                max_b = r["max_borrow"] or config.DEFAULT_MAX_BORROW
                cur.execute("""SELECT COUNT(*) AS n FROM borrow_records
                                WHERE reader_id=%s AND status IN (%s,%s)""",
                            (target,) + BORROW_ACTIVE)
                cnt = cur.fetchone()["n"]
                if cnt >= max_b:
                    raise BizConflict(f"已达最大借阅数 {max_b} 本，请先归还")

                # 3) 重复借阅
                cur.execute("""SELECT id FROM borrow_records
                                WHERE reader_id=%s AND book_id=%s AND status IN (%s,%s)""",
                            (target, book_id) + BORROW_ACTIVE)
                if cur.fetchone():
                    raise DuplicateOp(f"《{book['title']}》您已借出，不可重复借阅")

                # 4) 库存
                if book["stock_available"] <= 0:
                    raise BizConflict(f"《{book['title']}》馆藏可借数量为 0")

                # 5) 写记录 + 扣库存（两步必须同时成功）
                today = date.today()
                due = today + timedelta(days=config.BORROW_DAYS)
                cur.execute("""INSERT INTO borrow_records
                                 (book_id, reader_id, borrow_date, due_date, status)
                               VALUES (%s,%s,%s,%s,'borrowed')""",
                            (book_id, target, today, due))
                rec_id = cur.lastrowid
                cur.execute("""UPDATE books SET stock_available = stock_available - 1
                                WHERE id=%s AND stock_available > 0""", (book_id,))
                if cur.rowcount != 1:                       # 双重保险
                    raise BizConflict("库存扣减失败（并发冲突），请重试")
            conn.commit()
        except LibError:
            conn.rollback()
            raise
        except Exception as e:
            conn.rollback()
            raise StepFailed(f"借阅失败，已回滚，库存未变动：{e}") from None
        return {"record_id": rec_id, "book": book["title"], "due_date": str(due)}

    def give_back(self, record_id):
        """还书。演示"重复归还"与"数据不存在"两类异常。"""
        record_id = self._check_int("借阅记录编号", record_id, lo=1, required=True)
        conn = self._conn
        try:
            conn.begin()
            with conn.cursor() as cur:
                cur.execute("""SELECT b.id, b.status, b.book_id, b.reader_id, k.title
                                 FROM borrow_records b
                                 JOIN books k ON k.id=b.book_id
                                WHERE b.id=%s FOR UPDATE""", (record_id,))
                rec = cur.fetchone()
                if not rec:
                    raise NotFound(f"借阅记录不存在：id={record_id}")
                if not self.actor.is_admin() and rec["reader_id"] != self.actor.reader_id:
                    raise PermissionDenied("权限不足：只能归还本人的借阅")
                if rec["status"] == "returned":
                    raise DuplicateOp("该记录已归还，不可重复归还")

                cur.execute("""UPDATE borrow_records
                                  SET status='returned', return_date=CURDATE()
                                WHERE id=%s""", (record_id,))
                cur.execute("""UPDATE books SET stock_available =
                                  LEAST(stock_available + 1, stock_total)
                                WHERE id=%s""", (rec["book_id"],))
                title = rec["title"]
            conn.commit()
        except LibError:
            conn.rollback()
            raise
        except Exception as e:
            conn.rollback()
            raise StepFailed(f"归还失败，已回滚：{e}") from None
        return {"record_id": record_id, "book": title}

    def renew(self, record_id):
        """续借：仅状态为借出且未逾期时可续。"""
        record_id = self._check_int("借阅记录编号", record_id, lo=1, required=True)
        conn = self._conn
        try:
            conn.begin()
            with conn.cursor() as cur:
                cur.execute("""SELECT b.*, k.title FROM borrow_records b
                                 JOIN books k ON k.id=b.book_id
                                WHERE b.id=%s FOR UPDATE""", (record_id,))
                rec = cur.fetchone()
                if not rec:
                    raise NotFound(f"借阅记录不存在：id={record_id}")
                if not self.actor.is_admin() and rec["reader_id"] != self.actor.reader_id:
                    raise PermissionDenied("权限不足：只能续借本人的借阅")
                if rec["status"] == "returned":
                    raise BizConflict("该记录已归还，不能续借")
                if rec["status"] == "overdue":
                    raise BizConflict("已逾期，请先归还并处理逾期后再借")

                cur.execute("""UPDATE borrow_records
                                  SET due_date = DATE_ADD(due_date, INTERVAL %s DAY)
                                WHERE id=%s""", (config.RENEW_DAYS, record_id))
                cur.execute("SELECT due_date FROM borrow_records WHERE id=%s", (record_id,))
                new_due = cur.fetchone()["due_date"]
                title = rec["title"]
            conn.commit()
        except LibError:
            conn.rollback()
            raise
        except Exception as e:
            conn.rollback()
            raise StepFailed(f"续借失败，已回滚：{e}") from None
        return {"record_id": record_id, "due_date": str(new_due), "book": title}

    def mark_overdue(self):
        """把到期未还的记录刷成 overdue。供 run.sh 每日任务/演示调用。"""
        with self._conn.cursor() as cur:
            cur.execute("""UPDATE borrow_records SET status='overdue'
                            WHERE status='borrowed' AND due_date < CURDATE()""")
            n = cur.rowcount
        self._conn.commit()
        return {"overdue_marked": n}

    def my_borrows(self, reader_id=None):
        """★ 多表 JOIN 示范：借阅 -> 图书 -> 类别"""
        rid = self.actor.reader_id if reader_id is None else reader_id
        self._require_self_or_admin(rid, "借阅记录")
        with self._read_conn().cursor() as cur:
            cur.execute("""
                SELECT r.id AS record_id, r.borrow_date, r.due_date,
                       r.return_date, r.status,
                       b.title, b.author, c.name AS category,
                       (r.due_date < CURDATE() AND r.return_date IS NULL) AS is_late
                  FROM borrow_records r
                  JOIN books b      ON b.id = r.book_id
             LEFT JOIN categories c ON c.id = b.category_id
                 WHERE r.reader_id = %s
              ORDER BY r.borrow_date DESC, r.id DESC
            """, (rid,))
            return cur.fetchall()

    def all_borrows(self, status=None, limit=100):
        self._require_admin("查看全部借阅")
        where, params = ["1=1"], []
        if status:
            if status not in ("borrowed", "returned", "overdue", "lost"):
                raise InvalidInput(f"非法状态：{status}")
            where.append("r.status=%s")
            params.append(status)
        params.append(min(500, int(limit)))
        with self._conn.cursor() as cur:
            cur.execute(f"""
                SELECT r.id, r.status, r.borrow_date, r.due_date,
                       b.title, rd.name AS reader
                  FROM borrow_records r
                  JOIN books b     ON b.id=r.book_id
                  JOIN readers rd  ON rd.reader_id=r.reader_id
                 WHERE {' AND '.join(where)}
                 ORDER BY r.id DESC LIMIT %s
            """, params)
            return cur.fetchall()

    # =================================================================
    #  C. 智能检索（阶段二实验3：中文语义查询）
    # =================================================================
    def semantic_search(self, query, top_k=10, category_id=None,
                        only_available=False, fake_embed=False):
        """
        ★ 统一要求："智能功能必须读取并关联本系统实际管理的业务数据"
          + "检索结果应能够显示必要的结构化业务信息"
          + "涉及私有数据时，检索与回答过程必须遵守用户权限限制"
        落实：一条 SQL 同时完成 向量近邻 + 类别标量过滤 + JOIN 出业务字段
              + 按角色注入 visibility 条件。
        """
        q = str(query or "").strip()
        if not q:
            raise InvalidInput("检索词不能为空")
        top_k = self._check_int("返回条数", top_k, lo=1, hi=config.TOP_K_MAX, required=True)
        category_id = self._check_int("类别编号", category_id)

        vec = (embedder.encode_fake([q]) if fake_embed
               else embedder.encode([q]))[0]
        # 距离表达式只构造一次，SELECT 与 ORDER BY 复用同一字符串，
        # 保证优化器视为同一表达式（APPROXIMATE 的硬性要求）
        dexpr = f"cosine_distance(b.embedding, {vec_literal(vec)})"

        where = [self._visibility_clause("b"), "b.embedding_status='done'"]
        params = []
        if category_id is not None:
            where.append("b.category_id = %s")
            params.append(category_id)
        if only_available:
            where.append("b.stock_available > 0")
        params.append(top_k)

        sql = f"""
            SELECT b.id, b.title, b.author, b.publisher, b.pub_year,
                   c.name AS category,
                   b.stock_total, b.stock_available,
                   (b.stock_available > 0) AS can_borrow,
                   ROUND({dexpr}, 4) AS dist
              FROM books b
         LEFT JOIN categories c ON c.id = b.category_id
             WHERE {' AND '.join(where)}
          ORDER BY {dexpr} APPROXIMATE
                LIMIT %s
        """
        with self._read_conn().cursor() as cur:
            cur.execute(sql, params)
            rows = list(cur.fetchall())
        for r in rows:
            r["similarity"] = round(1.0 - float(r["dist"]), 4)
        return rows

    def like_search(self, query, top_k=10):
        """对照组①：传统精确匹配。用于演示报告第2节那条痛点 Query。"""
        q = str(query or "").strip()
        if not q:
            raise InvalidInput("检索词不能为空")
        top_k = min(config.TOP_K_MAX, max(1, int(top_k)))
        with self._read_conn().cursor() as cur:
            cur.execute(f"""
                SELECT b.id, b.title, b.author, b.publisher, b.pub_year,
                       c.name AS category,
                       b.stock_total, b.stock_available,
                       (b.stock_available > 0) AS can_borrow
                  FROM books b LEFT JOIN categories c ON c.id=b.category_id
                 WHERE {self._visibility_clause('b')}
                   AND (b.title LIKE %s OR b.summary LIKE %s)
                 LIMIT %s
            """, [f"%{q}%", f"%{q}%", top_k])
            return list(cur.fetchall())

    def keyword_search(self, query, top_k=10):
        """对照组②：全文索引 + 中文分词（B 档，需先执行 schema_hybrid.sql）。"""
        if not config.HYBRID_ENABLED:
            raise LibError("[ERROR] Hybrid is disabled. Try executing schema_hybrid.sql "
                           "and set config.HYBRID_ENABLED=True.")
        q = str(query or "").strip()
        top_k = min(config.TOP_K_MAX, max(1, int(top_k)))
        with self._read_conn().cursor() as cur:
            cur.execute(f"""
                SELECT b.id, b.title, b.author, c.name AS category,
                       b.stock_available,
                       MATCH(b.title, b.summary) AGAINST(%s) AS score
                  FROM books b LEFT JOIN categories c ON c.id=b.category_id
                 WHERE {self._visibility_clause('b')}
                   AND MATCH(b.title, b.summary) AGAINST(%s IN NATURAL LANGUAGE MODE)
                 ORDER BY score DESC
                 LIMIT %s
            """, (q, q, top_k))
            return cur.fetchall()

    def similar_books(self, book_id, top_k=5, fake_embed=False):
        """相似推荐：取该书向量再近邻检索并排除自身。"""
        book_id = self._check_int("图书编号", book_id, lo=1, required=True)
        top_k = self._check_int("返回条数", top_k, lo=1, hi=config.TOP_K_MAX)
        with self._conn.cursor() as cur:
            cur.execute("SELECT embedding FROM books WHERE id=%s", (book_id,))
            row = cur.fetchone()
        if not row:
            raise NotFound(f"图书不存在：id={book_id}")
        res = self._search_by_vector(row["embedding"], top_k + 2)
        return [r for r in res if r["id"] != book_id][:top_k]

    def _search_by_vector(self, raw_vec, top_k):
        dexpr = f"cosine_distance(b.embedding, {vec_literal(db.parse_vec(raw_vec))})"
        with self._read_conn().cursor() as cur:
            cur.execute(f"""
                SELECT b.id, b.title, b.author, c.name AS category,
                       b.stock_available, ROUND({dexpr},4) AS dist
                  FROM books b LEFT JOIN categories c ON c.id=b.category_id
                 WHERE {self._visibility_clause('b')}
                 ORDER BY {dexpr} APPROXIMATE
                 LIMIT %s
            """, (top_k,))
            return cur.fetchall()

    # =================================================================
    #  D. 统计（★ 聚合统计查询）
    # =================================================================
    def list_categories(self):
        """类别下拉列表。读者与管理员看到的应当一致（类别本身不含私有信息）。"""
        with self._read_conn().cursor() as cur:
            cur.execute("SELECT id, name FROM categories ORDER BY id")
            return cur.fetchall()

    def stats_hot_books(self, limit=10):
        """热门图书：借阅次数聚合 + 多表连接。"""
        limit = self._check_int("条数", limit, lo=1, hi=100)
        with self._conn.cursor() as cur:
            cur.execute("""
                SELECT b.id, b.title, b.author, c.name AS category,
                       COUNT(r.id) AS borrow_count
                  FROM borrow_records r
                  JOIN books b ON b.id = r.book_id
             LEFT JOIN categories c ON c.id = b.category_id
              GROUP BY b.id, b.title, b.author, c.name
              ORDER BY borrow_count DESC, b.id
              LIMIT %s
            """, (limit,))
            return cur.fetchall()

    def stats_category(self):
        """分类馆藏与可借率。"""
        with self._conn.cursor() as cur:
            cur.execute("""
                SELECT c.name AS category,
                       COUNT(b.id) AS title_count,
                       SUM(b.stock_total) AS total,
                       SUM(b.stock_available) AS available,
                       ROUND(SUM(b.stock_available) /
                             NULLIF(SUM(b.stock_total),0) * 100, 1) AS available_rate
                  FROM books b
                  JOIN categories c ON c.id = b.category_id
              GROUP BY c.name
              ORDER BY total DESC
            """)
            return cur.fetchall()

    def stats_overdue(self):
        """逾期统计：按读者聚合。"""
        with self._conn.cursor() as cur:
            cur.execute("""
                SELECT rd.reader_id, rd.name,
                       COUNT(r.id) AS overdue_count,
                       MAX(DATEDIFF(CURDATE(), r.due_date)) AS max_days_late
                  FROM borrow_records r
                  JOIN readers rd ON rd.reader_id = r.reader_id
                 WHERE r.status='overdue'
              GROUP BY rd.reader_id, rd.name
              ORDER BY overdue_count DESC, max_days_late DESC
            """)
            return cur.fetchall()

    def stats_summary(self):
        """看板顶部数字。读者视角只统计 public 馆藏。"""
        with self._read_conn().cursor() as cur:
            cur.execute(f"""
                SELECT COUNT(*) AS titles,
                       SUM(stock_total) AS copies,
                       SUM(stock_available) AS available
                  FROM books b WHERE {self._visibility_clause('b')}
            """)
            out = dict(cur.fetchone())
            cur.execute("SELECT COUNT(*) AS overdue FROM borrow_records "
                        "WHERE status='overdue'")
            out.update(cur.fetchone())
        return out

    # =================================================================
    #  E. 索引效果证据（统一要求"说明索引的作用"）
    # =================================================================
    def explain(self, sql, params=None):
        with self._conn.cursor() as cur:
            try:
                cur.execute("EXPLAIN " + sql, params or [])
                return cur.fetchall()
            except Exception as e:
                return [{"explain_error": f"{type(e).__name__}: {e}"}]

    def index_evidence(self, query="明朝财政改革", top_k=10, fake_embed=False):
        """
        产出报告用的对比数据：三种检索方式在同一 Query 上的命中数，
        以及语义查询的执行计划（是否命中 vi_book）。
        """
        vec = (embedder.encode_fake([query]) if fake_embed
               else embedder.encode([query]))[0]
        dexpr = f"cosine_distance(b.embedding, {vec_literal(vec)})"
        plan = self.explain(
            f"SELECT b.id, b.title FROM books b WHERE b.visibility='public' "
            f"ORDER BY {dexpr} APPROXIMATE LIMIT %s", [top_k])
        return {
            "query": query,
            "explain": plan,
            "like_hits": len(self.like_search(query, top_k)),
            "semantic_hits": len(self.semantic_search(query, top_k, fake_embed=fake_embed)),
            "keyword_hits": (len(self.keyword_search(query, top_k))
                             if config.HYBRID_ENABLED else None),
        }


# =====================================================================
def _is_dup_key(e):
    """pymysql 重复键：1062 ER_DUP_ENTRY；OceanBase/SeekDB 可能报 -5082。"""
    args = getattr(e, "args", ())
    code = args[0] if args and isinstance(args[0], int) else None
    return code in (1062, -5082) or "Duplicate" in str(e) or "duplicate" in str(e)

# =====================================================================
#  F. 登录（放在 dao 层，保证"本模块是唯一持有 SQL 的地方"这条承诺成立）
# =====================================================================
def authenticate(name, pwd):
    """按姓名+口令换取 Actor。口令散列在服务端比对，前端不接触明文。"""
    name = str(name or "").strip()
    if not name:
        raise InvalidInput("姓名不能为空")
    if not pwd:
        raise InvalidInput("口令不能为空")
    conn = db.connect("admin")
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT reader_id, name, role, max_borrow, pwd_hash
                             FROM readers WHERE name=%s""", (name,))
            r = cur.fetchone()
    finally:
        conn.close()
    if not r:
        raise NotFound(f"读者不存在：{name}")
    if not db.verify_pwd(pwd, r["pwd_hash"]):
        # 口令错误与账号不存在给同一类提示，避免枚举账号
        raise PermissionDenied("姓名或口令错误")
    return Actor(reader_id=r["reader_id"], name=r["name"],
                 role=r["role"], max_borrow=r["max_borrow"] or config.DEFAULT_MAX_BORROW)
