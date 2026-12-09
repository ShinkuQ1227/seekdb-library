# 基于 SeekDB 的智能图书馆管理系统 · 期末综合应用代码

> 代码仓库：<https://github.com/ShinkuQ1227/seekdb-library>
> 数据库：SeekDB 源码编译版（fork 自 <https://github.com/Hexa5586/seekdb-fork>），跑在 WSL2 Ubuntu 22.04
> 团队：赵子源(202400130001, 组长) / 许竞舟(202400130048) / 崔家硕(202400130131)，计科 24.1
> 数据库：SeekDB 单机版，端口 **2881**，库名 **semantic_lab**，MySQL 协议兼容

一份代码同时满足统一要求的四项必做能力：**图书管理(CRUD) + 借阅服务(事务) + 智能检索(向量) + 统计分析(视图/聚合)**，
并附 3 张加分项（关键词检索 / 混合检索 / 多用户权限）。全部功能落在**同一个 SeekDB 实例**里，没有第二套存储，
因此不存在"业务表和向量库不一致"的问题。

---

## 一、目录结构

```
SEEKDB/
├── config.py               所有可调参数（连接、模型维度、借期、档位开关）
├── db.py                   连接工厂 + 6 类业务异常 + 向量字面量 + 口令散列   ← 无 SQL
├── embedder.py             文本 → 512 维向量（真实模型 / 确定性伪向量两种模式）
├── dao.py                  唯一持有 SQL 的模块：CRUD / 借阅事务 / 检索 / 统计 / 鉴权
├── app.py                  FastAPI：只做路由、会话、HTTP 码映射            ← 无 SQL、无业务规则
├── static/index.html       单页前端（登录/检索/采编/借阅/看板）            ← 无 SQL、无业务规则
├── init_db.py              建库建表 + CSV 批量导入 + 建索引 + 种子数据
├── demo.py                 答辩取证脚本：三方检索对比，结果落 JSON
├── schema.sql              4 张关联表 + 向量索引 DDL（附每个索引的作用注释）
├── schema_hybrid.sql       B 档：IK 全文索引（加分项，可跳过）
├── provision_users.sql     权限证据链第三层：读者账号 GRANT
├── requirements.txt        PyMySQL / FastAPI / uvicorn / sentence-transformers / pandas / pytest
├── run.sh                  一键：起库 → 建库导入 → 跑测试 → 起服务
├── ensure.sh               幂等启动 SeekDB 实例（专治中期遇到的 pid 残留坑）
├── CHECKLIST_LINUX.md      Linux 侧交接清单：20 项方言核实 + 15 条数据集注意点
├── queries.txt             演示/评测 Query 集
├── data/README.md          数据集来源、字段映射、耗时参考（CSV 不进仓库）
├── spikes/                 W1 可行性验证：spike1 连接与向量 / spike2 权限 / spike3 中文分词
└── tests/                  pytest：借阅事务与并发 / 六类异常 / 索引效果取证
```

## 二、分层架构（统一要求"关键校验不得仅在前端"的落实方式）

```
        浏览器  static/index.html
          |  只有 fetch 和渲染，任何输入都允许被绕过
          v  HTTP JSON
        app.py                会话 / 角色注入 Actor / LibError -> HTTP 状态码
          |                     <- 这一层没有 SQL，也没有 if 判断库存
          v
        dao.py                权限证据链 L2
          |                    1) 写操作先判角色 2) 读操作注入 visibility
          |                    3) 全部 SQL 参数化 4) 库存/上限/重复在事务内校验
          v
        db.py -> PyMySQL -> SeekDB(2881)
                     权限证据链 L3：读者走 lib_reader 账号，
                     没有 books 的 UPDATE/DELETE 权限（provision_users.sql）
```

自己验证这条承诺（跑完应只看到 `dao.py` 里的语句）：

```bash
grep -rn "SELECT \|INSERT INTO\|UPDATE \|DELETE FROM" app.py static/index.html
```

`app.py` 顶部注释里有一行示例文字会命中一次，`index.html` 命中的是 `<select>` 标签，不是 SQL。

## 三、快速开始（在 WSL2 里跑，不要在 Windows 里跑）

```bash
cd ~/seekdb-fork && ./build.sh            # 中期已验证的源码编译方式
bash ensure.sh                            # 幂等启动实例（处理 pid 残留）
pip install -r requirements.txt
python spikes/spike1_pymysql.py           # 先确认 PyMySQL 能连、能读写 VECTOR
python init_db.py --csv ~/data/chinese_book_classification.csv
python -m pytest tests -v                 # 借阅事务/并发/异常/索引
python app.py                             # 打开 http://127.0.0.1:8000
python demo.py                            # 痛点 Query 三方对比，输出到 tests/out/
```

演示账号（`init_db.py` 写入，口令只存 SHA-256 散列）：

| 姓名 | 角色 | 口令 | 可借上限 |
|------|------|------|----------|
| 赵管理员 | admin | `seekdb2026` | 99 |
| 许读者 | reader | `seekdb2026` | 5 |
| 崔读者 | reader | `seekdb2026` | 5 |

---

## 四、统一要求逐条落地对照

| 统一要求 | 代码位置 | 怎么验证 |
|---|---|---|
| 至少 3 张有关联的业务表，自建 SQL 建表 | `schema.sql`：categories / books / readers / borrow_records，2 处外键 | `mysql> SHOW TABLES; SHOW CREATE TABLE books\G` |
| ≥1000 行真实数据 + 完整 CRUD | `init_db.py` 导入飞桨中文图书数据集(5 万册) | `python init_db.py` 后 `SELECT COUNT(*) FROM books;` |
| 结构化 + 非结构化混合存储 | books 里 VARCHAR/TEXT 与 `embedding VECTOR(512)` 同行 | `schema.sql` 第 2 张表 |
| 智能功能必须读取并关联真实业务数据 | `dao.semantic_search()` 一条 SQL 里做 向量TopK + 类别标量过滤 + JOIN 出书名/作者/库存 | 检索结果带 `can_borrow`、`stock_available` |
| 私有数据检索遵守用户权限 | `dao._visibility_clause()` 按角色注入 `visibility='public'`；读者看不到 internal | `tests/test_borrow_tx.py` 越权用例 |
| 一致性场景 ≥1 | `dao.borrow()`：行锁 + 5 步校验 + 两条写语句同事务 | `pytest tests/test_borrow_tx.py -v`（含并发不超卖） |
| 至少 2 类角色，每类 ≥2 个核心操作 | admin：采编/上架/删除/全馆借阅管理/统计；reader：检索/借/还/续借/我的借阅 | 前端登录两个账号各点一遍 |
| 异常处理 6 类 | `db.py` 六个异常类，`dao.py` 逐场景抛出 | `pytest tests/test_exceptions.py -v` |
| 说明索引作用 | `schema.sql` 注释 + `tests/test_index_effect.py` 执行计划取证 | 见第八节 |
| 关键操作在数据库/服务端校验 | 三层证据链（见第二节） | `pytest tests/test_exceptions.py::test_no_privilege_direct_sql` |
| 可运行演示材料 | `app.py` + `static/index.html` + `demo.py` | `bash run.sh` |
| 优先采用 SeekDB 的 SQL 能力 | 全系统只用 SeekDB：关系表 / 向量索引 / 全文索引 / 事务 / 账号权限全在一处 | 代码里没有第二个客户端库 |

## 五、三档裁剪（时间不够时按这个顺序砍，代码不用改结构）

| 档位 | 开关 | 内容 | 对应报告承诺 |
|---|---|---|---|
| **C 保底** | 默认 | 单库 SQL + 图书CRUD + 借阅事务 + 语义检索 + 统计看板 + 角色鉴权 | 与中期"计划"完全一致，稳过必做项 |
| **B 推荐** | `export SEEKDB_HYBRID=1` + `python init_db.py --hybrid` | 加 IK 全文索引，检索页出现"LIKE / 全文 / 语义"三方对比 | 报告"扩展实验"一节，加分 |
| **A 加分** | 再加 `SEEKDB_ROLE_ACCOUNTS=1` + `mysql < provision_users.sql` | 数据库账号级 GRANT，读者连接换 `lib_reader` | 权限证据链 L3，答辩最硬的一张牌 |

C 档与 B 档之间只由 `config.HYBRID_ENABLED` 一个布尔量控制，`dao.keyword_search()` 在未开 B 档时
明确抛 `LibError` 提示"请先执行 schema_hybrid.sql"，不会静默返回空列表 —— 报告数据造假的最小成本防线。

## 六、索引清单与各自作用（`schema.sql` 里同步注释）

| 索引 | 定义 | 作用 | 没有它会怎样 |
|---|---|---|---|
| `uk_isbn` | books(isbn) UNIQUE | 防重复入库；ISBN 等值定位 | 同一本书被导两次，语义结果重复刷屏 |
| `idx_author` | books(author) | 按作者检索走索引 | 5 万行全表扫描 |
| `idx_cat` | books(category_id) | 类别过滤 + 与 categories 连接 | 类别筛选与聚合统计变慢 |
| `idx_reader_status` | borrow_records(reader_id,status) | 覆盖最高频的"我的在借"查询 | 每次打开借阅页都扫全记录表 |
| `idx_book` | borrow_records(book_id) | 某本书的借阅历史 / 删除前的引用检查 | `delete_book` 的 COUNT 检查变全表扫 |
| `vi_book` | books(embedding) **VECTOR HNSW** | Top-K 语义检索免于 5 万行全量算距离 | 仍正确但每行都要算 512 维余弦 |
| `ft_book` | books(title,summary) **FULLTEXT + IK** | B 档中文分词关键词检索 | 关键词检索退化成 LIKE |

## 七、异常六类与对应实现

| 类型 | 异常类 | 触发场景（代码位置） | 用户看到的 |
|---|---|---|---|
| 非法输入 | `InvalidInput` | 书名为空/超长、可见性白名单外、top_k 越界（`dao._check_*`） | 400 + 具体字段名 |
| 重复操作 | `DuplicateOp` | 重复 ISBN、重复借阅、重复归还 | 409 + "已借出/已归还" |
| 无权限 | `PermissionDenied` | 读者调用采编/删除、访问他人借阅、口令错误 | 403 |
| 业务约束冲突 | `BizConflict` | 库存为 0、超借阅上限、有在借记录不许删 | 409 |
| 数据不存在 | `NotFound` | id 不存在，或存在但当前角色无权可见（合并回答，防探测） | 404 |
| 关键步骤失败 | `StepFailed` | 事务中途异常，已 `ROLLBACK` | 500 + "已回滚，库状态未变动" |

---

## 八、W1 三个 spike：先验证再写业务代码

| 脚本 | 验证什么 | 通过标准 | 失败的降级动作 |
|---|---|---|---|
| `spikes/spike1_pymysql.py` | PyMySQL 连 2881；`VECTOR(512)` 读写；`ORDER BY cosine_distance(...) APPROXIMATE LIMIT n` 走 HNSW；事务回滚 | 7 项全 OK | 若 APPROXIMATE 不认：退回"取回全量向量 + 内存算余弦"，报告如实说明索引未生效 |
| `spikes/spike2_grant.py` | 是否支持 `CREATE USER` / `GRANT` / 未授权语句被拒 | 8 步全 OK → 开 A 档 | 不支持 → `USE_ROLE_ACCOUNTS=0`，权限只讲 L2（dao 层），报告删掉 L3 表述 |
| `spikes/spike3_ik.py` | IK / jieba / 无 parser 三种全文索引能否建并命中中文词 | 任一种可用 → 开 B 档 | 都不可用 → 删 `schema_hybrid.sql`，"关键词检索"改写成 LIKE 对照组并说明局限 |

每个脚本末尾都会打印一行**建议**（"→ 建议：可开 A 档"之类），照着它改 `config.py` 开关即可，不用改代码逻辑。

## 九、为什么换掉中期的 obclient 方案

中期 `query_books.py` 是 `subprocess` 调 obclient，再把 stdout 按分隔符切回 Python：

| 问题 | 期末做法 |
|---|---|
| 参数只能拼进命令行字符串，有注入面，中文还要过两层 shell 编码 | PyMySQL 参数化 `%s`，连接层直接 utf8mb4 |
| 结果按文本解析，书名里出现分隔符就错位；NULL 与空串分不开 | DictCursor 返回真正的 dict / None |
| 没有事务，BEGIN/COMMIT 跨进程无法保持 | 同一连接内 `begin()/commit()/rollback()`，`SELECT ... FOR UPDATE` 才有效 |
| 每次查询起一个进程，慢且无法连接池 | 长连接 |
| 官方文档点名 MySQL 兼容协议下 Python 用 PyMySQL | 与官方推荐一致，答辩站得住 |

## 十、已知坑（都已在代码里规避，别再踩）

1. **`build/dev-instance/run/seekdb.pid` 残留**：上次异常退出后 `start.sh` 会报 `seekdb pid=xxx is not running`。
   `ensure.sh` 的处理是：pid 文件里的进程若不存在则删 pid 再启动，别手工 `rm -rf` 整个 run 目录（会丢数据）。
2. **`VECTOR(512)` 的 512 与模型绑死**：换 embedding 模型必须 `python init_db.py --reset` 重灌，
   不能只改 `config.EMBED_MODEL`。
3. **APPROXIMATE 语法是硬约束**：`ORDER BY <距离函数> APPROXIMATE LIMIT n`，缺 LIMIT 直接报错；
   一条语句里只能有一个向量条件；且 SELECT 与 ORDER BY 里的距离表达式必须是同一字符串
   （`dao.py` 里 `dexpr` 只构造一次就是为这个）。
4. **多列全文索引要求各列字符集一致**：`books` 与 `categories` 都显式写了 `utf8mb4`，
   中期没建全文索引所以没暴露。
5. **稠密向量上限 16000 维**：本系统 512 维，安全。
6. **伪向量**：`--fake-embed` / `encode_fake()` 只用于验证管线，**检索结果无意义，任何截图与数字都不能进报告**。
   `demo.py` 与 `tests/` 都会在开头明确打印当前是哪种模式。
7. **导入性能**：中期逐行 INSERT，5 万册是小时级；`init_db.py` 已改成
   批量 encode + `executemany` + 分块 commit，并把建索引放到数据入库之后
   （边插边建 HNSW 会显著拖慢）。
8. **`hash()` 有进程随机盐**：早期用 `hash(title)` 生成兜底 ISBN，两次运行会得到不同值导致重复导入，
   现改用 `md5` 的稳定散列。
9. **批量插入的包大小受 `max_allowed_packet` 限制**：每行内联 512 维向量约 5KB，
   `chunk=2000` 会拼出 ~10MB 的单包 SQL。`init_db.py` 现默认 `chunk=200`（≈1MB/包），
   确认服务端上限够大可用 `SEEKDB_CHUNK=2000` 调回去。
10. **全新环境的建库顺序**：库不存在时裸 `USE semantic_lab` 会报 1046/1049。
    现在 `init_db.ensure_database()` 与 `spike1 [1b]` 都会先建库再切库；
    `db.connect()` 遇 1049 降级为"不选库连接"，避免把"库还没建"误报成"连不上"。

## 十一、测试覆盖（`pytest -v` 即答辩材料）

| 文件 | 关键用例 | 覆盖的要求 |
|---|---|---|
| `tests/test_borrow_tx.py` | 借还闭环 / 库存为 0 被拒 / **中途故障全回滚** / **8 线程抢 1 册恰好 1 人成功且库存不为负** / 上限 / 重复借 / 重复还 / 续借 / 在借不可删 | 一致性场景、引用完整性、事务原子性 |
| `tests/test_exceptions.py` | 六类异常逐条 + SQL 注入串被当普通字符串 + **`test_no_privilege_direct_sql` 用读者账号直连改删被数据库拒绝** | 异常处理、"不得仅前端限制" |
| `tests/test_index_effect.py` | 向量索引存在性、语义查询 EXPLAIN 取证写 `tests/out/`，可选开关做"删索引 vs 建索引"耗时对比 | 索引作用说明 |
| `tests/conftest.py` | 库连不上整组 skip；测试数据带 uuid 后缀并自动清理 | 可重复运行 |

并发用例是答辩现场最硬的一页：**没有 `FOR UPDATE` 时第二个事务会读到同一个 `stock_available=1`，
各自减 1 得到 -1；有行锁则后到者读到已扣减的值并被 `BizConflict` 拦下。**

## 十二、答辩演示动线（约 6 分钟）

1. `bash run.sh` —— 从空目录到服务起来，证明可复现（提前录一段 30 秒的导入片段剪进去）。
2. 登录 许读者 → 语义检索"讲讲明朝财政改革的书籍" → 命中《万历十五年》《显微镜下的大明》等
   语义相关书（库里没有一本标题含"财政改革"）；同 Query 切"精确匹配"标签页 → **0 命中**。这一屏就是痛点页。
3. 借书 → 再点借 → 提示"已借出"（异常②）；库存变 0 后另一个账号借 → "可借数量为 0"（异常④）。
4. `pytest tests/test_borrow_tx.py::test_concurrent_borrow_no_oversell -v -s` —— 8 线程恰好 1 人成功。
5. 换 赵管理员 → 采编页新增一本书（填简介，向量即时生成）→ 立刻能检索到；
   删一本在借的书 → 被引用完整性拦下（异常④）。
6. 统计看板 → 说明索引作用 + `test_no_privilege_direct_sql` 那条越权被数据库拒绝的日志。

---

## 十三、故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `pymysql.err.OperationalError (2003) Can't connect` | 实例没起 / 端口不是 2881 / 在 Windows 侧连 WSL 端口未透传 | `bash ensure.sh`；`python spikes/spike1_pymysql.py`；Windows 侧访问用 WSL 的 IP 或 `netsh portproxy` |
| `seekdb pid=xxx is not running` | 上次退出留下 pid 文件 | `bash ensure.sh` 会自动清理；手工删 `build/dev-instance/run/seekdb.pid`（只删这个文件） |
| `Unknown column 'embedding'` / 建表报向量类型不认 | 实例是旧二进制或走了 MySQL 模式的租户 | 确认是源码编译的 seekdb；`SELECT VERSION();` 记进报告 |
| `ORDER BY ... APPROXIMATE` 报错 | 缺 LIMIT / 距离表达式两处不一致 / 没建 vi_book | 用 `dao.index_evidence()` 看 EXPLAIN；先 `python init_db.py` 建索引 |
| `Illegal mix of collations` 或全文索引建失败 | 多列全文索引列字符集不一致 | 用 `schema.sql` 重建（全库 utf8mb4），或 `--reset` |
| 语义检索结果全是同一段文字 | 用了 `--fake-embed` 导入 | 真实模型重灌：`python init_db.py --reset --csv ...` |
| pytest 全 skip | 数据库不可达（设计如此，不误报失败） | 先跑 spike1；再确认 `init_db.py` 已建库导数据 |
| `(1049) Unknown database 'semantic_lab'` | 全新环境，库还没建 | 本包已处理：`spike1 [1b]` / `init_db.py` 会自动建库。若仍报，说明用的是旧版代码包 |
| 控制台中文乱码 | Windows PowerShell 代码页问题，文件本身 UTF-8 正确 | 在 WSL 里跑，或 `chcp 65001`；**不要为此改源文件编码** |

## 十四、环境变量（覆盖 `config.py`，不要把密码写进仓库）

```bash
export SEEKDB_HOST=127.0.0.1      SEEKDB_PORT=2881
export SEEKDB_DB=semantic_lab     SEEKDB_USER=root
export SEEKDB_PASSWORD=...        # 只在演示机本地设置
export SEEKDB_BOOK_CSV=~/data/chinese_book_classification.csv
export SEEKDB_HYBRID=1            # B 档
export SEEKDB_ROLE_ACCOUNTS=1     # A 档
export SEEKDB_INDEX_REBUILD=1     # 让索引用例做删建对比（会拖慢且短暂降低检索性能）
```

## 十五、报告需要同步的几处

| 中期/阶段性报告原表述 | 现在应写成 |
|---|---|
| "通过 obclient 命令行执行 SQL" | "通过 PyMySQL 以 MySQL 协议连接 SeekDB（官方推荐的 Python 接入方式）" |
| "`build_from_csv.py` 逐行插入" | "`init_db.py` 批量 encode + `executemany` + 分块提交，先灌数据后建 HNSW 索引" |
| 索引作用靠文字说明 | 补 `tests/out/index_evidence.json` 的 EXPLAIN 与可选的删建对比耗时 |
| 异常处理"用 try/except 捕获" | 六个命名异常类 + `app.py` 统一映射 HTTP 状态码 + 对应 pytest 用例 |
| 权限"前端隐藏按钮" | 三层证据链：DB GRANT / dao 服务端鉴权 + visibility 注入 / 前端无逻辑，并给出被拒绝的日志 |
| 任何 `Recall@10 ≥ 80%` 的承诺 | 改成"实测值 + 评测集与打分脚本"，没跑出来就只写实验设计与已验证部分 |

## 十六、状态

- [x] 结构与全部代码已生成，模块级 import 冒烟通过
- [x] 已按"全新环境从零跑通"做过一轮静态修复（7 处，见 `CHECKLIST_LINUX.md` 第 0 节），
      并生成 Linux 侧交接核实清单（V01–V20 / D01–D15）
- [x] 语法检查：所有 `.py` 通过 `ast.parse`；`pytest --collect` 无错误
- [ ] **未在真实 SeekDB 上跑过**：本机是 Windows，实例在 WSL2。第一步请在 WSL 里
      `python spikes/spike1_pymysql.py`，把输出贴回来，我据此调整 SQL 方言细节
- [ ] 待 spike2 结果决定 A 档（`provision_users.sql` 是否可用）
- [ ] 待 spike3 结果决定 B 档（IK/jieba 哪个 parser 可用）
- [ ] 数据入库后的 Recall 评测集（50 条 Query）尚未生成
