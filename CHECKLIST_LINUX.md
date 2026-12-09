# Linux 侧交接：需核实项 + 数据集导入注意点

> 配套代码目录 `SEEKDB/`。这份文档只回答两个问题：
> 1. 你把它跑起来之后，**哪些东西必须逐项核实并回传**（V01–V20）；
> 2. **导入数据集**时会踩什么坑（D01–D15）。
>
> 架构说明、统一要求对照表、答辩动线、故障排查都在 `README.md`，这里不重复。
> 一句话优先级：**先让 spike1 全绿，再导数据，再跑 pytest**。顺序错了会拿到无意义的报错。

---

## 0. 交接包版本（重要：别拿旧包跑）

本包在交付前做过一轮"全新环境从零跑通"的静态修复，共 7 处。如果你手上有一份更早的副本，请以本包为准。

| 文件 | 改动 | 不改会怎样 |
|---|---|---|
| `db.py` | `connect()` 遇 1049 Unknown database 时降级为"不选库连接" | 库里还没有 `semantic_lab` 时，`spike1` 第一步就报"连不上"，掩盖真实的方言问题 |
| `init_db.py` | 新增 `ensure_database()`，在建库 / `--reset` / 结构自检之前执行 | 全新环境 `USE semantic_lab` 直接抛 1046/1049，导入根本跑不起来 |
| `spike1_pymysql.py` | 加 `[1b] 目标库存在并选中`；`[2]` 顺带打印 `sql_mode / charset / max_allowed_packet / transaction_isolation` | 少一轮关键参数取证，V07/V08/V09 无从判断 |
| `init_db.py` | 批量插入 `chunk` 由固定 2000 改为默认 200，可用 `SEEKDB_CHUNK` 覆盖 | 512 维向量内联后单条约 5KB，chunk=2000 会拼出 ~10MB 的单包 SQL，易撞 `max_allowed_packet` |
| `init_db.py` | `categories` 的映射键改用**截断前**的原始类别名 | 类别名超 64 字符时 `books.category_id` 静默为 NULL，外键关联断掉 |
| `tests/conftest.py` | 就绪判定从"能连上"改成"能连上且库和表都在" | 只起了服务没导数据时，用例会真报错而不是 skip，容易误判成代码有问题 |
| `app.py` | 模块 docstring 改为 raw 字符串 | 启动时一条 `SyntaxWarning: invalid escape sequence` |

本机（Windows，无真实库）回归：`pytest tests -q` → **6 passed / 21 skipped**，7 个模块 import 无告警。
也就是说：**逻辑自洽性已验，真库方言未验**。真库要验的活儿就是下面这张清单。

---

## 1. 最短取证动线（照抄，约 10 分钟拿到大部分结论）

```bash
# 0) 干净虚拟环境（系统 python 常缺包，也可能有 torch 冲突）
cd SEEKDB
python3 -m venv .venv && source .venv/bin/activate
python -V                      # 建议 3.9–3.12，记进回传
pip install -r requirements.txt
pip install cryptography       # V18：OceanBase 系认证插件可能需要，装上无害

# 1) 起库（幂等，专治 pid 残留）
SEEKDB_HOME=~/seekdb-fork bash ensure.sh     # 源码目录不在这里就改 SEEKDB_HOME

# 2) 方言冒烟——这一步的输出是本次交接最值钱的东西
python spikes/spike1_pymysql.py 2>&1 | tee /tmp/v_spike1.log

# 3) 小批量伪向量，只确认管线通（结果不可进报告）
python init_db.py --csv ~/data/chinese_book_classification.csv \
       --reset --limit 3000 --fake-embed 2>&1 | tee /tmp/v_init_small.log

# 4) 全套测试（此时库里有数据，skip 会明显减少）
python -m pytest tests -v 2>&1 | tee /tmp/v_pytest.log

# 5) 两个档位判定
python spikes/spike2_grant.py  2>&1 | tee /tmp/v_spike2.log   # 决定 USE_ROLE_ACCOUNTS
python spikes/spike3_ik.py     2>&1 | tee /tmp/v_spike3.log   # 决定 HYBRID 档位

# 6) 真实模型小批量：验语义质量，不是验管线
python init_db.py --csv ~/data/chinese_book_classification.csv \
       --reset --limit 5000 2>&1 | tee /tmp/v_init_real.log
python demo.py
```

**回传清单**（能给多少给多少，缺项请写"没做，原因是…"）：
`/tmp/v_spike1.log`、`/tmp/v_spike2.log`、`/tmp/v_spike3.log`、`/tmp/v_init_small.log`、
`/tmp/v_init_real.log`、`/tmp/v_pytest.log`、`tests/out/*.json`、`python -V`、
`spike1 [2]` 那一行参数、数据集列名清单（见 D04 的一行命令）。

注意：日志请**整段贴**或打包，不要只贴最后一句报错——本项目的判断大量依赖上下文（比如 `[2]` 里的 `max_allowed_packet`）。

---

## 2. 需要核实的 20 项（真库方言，代码里我没法验）

★ = 卡住就没法继续或必须改代码；其余项失败也能跑，但会影响报告口径。
需要回传时请**原样贴报错**（含错误码和整句话），不要复述成"报错了"。

| # | 核实项 | 怎么查 | 期望 | 失败的影响 |
|---|---|---|---|---|
| V01 ★ | 实例身份 | `spike1 [2]` 的 `VERSION()` | 含 SeekDB / OceanBase 字样 | 若是 MySQL/MariaDB，向量语法全废，说明连错端口 |
| V02 ★ | 是不是我们编译的 fork | `cd $SEEKDB_HOME && git log --oneline -1 && git remote -v` | 指向 `Hexa5586/seekdb-fork`，能报出 commit | 报告和答辩要写清"源码编译的 seekdb-fork + commit" |
| V03 | 端口与连通 | `ss -lntp` 找 2881 | 2881 在听 | 被别的 observer 占了 → `STOP_FIRST=1 bash ensure.sh` |
| V04 ★ | VECTOR 类型可用 | `spike1 [3]` | 写入读回都是 512 维 | 不支持 → 方案要重写，最高优先级回传 |
| V05 ★ | 向量索引语法 | `spike1 [5]`、`init_db` 的 `[index]` 段 | `HNSW 索引创建成功` | 参数名不同（1.3.0 改过语法）→ 我要改 `schema.sql` 与 `dao.py` |
| V06 ★ | APPROXIMATE 约束 | `spike1 [5]` | 最近邻 id 正确 | 语法受限 → 改 `dao.py` 里的 SQL 构造方式 |
| V07 | `max_allowed_packet` | `spike1 [2]` 已打印 | 越大越好（≥4MB） | 太小 → 导入 packet too large，把 `SEEKDB_CHUNK` 降到 50 |
| V08 | `sql_mode` | `spike1 [2]` | 记下来写进报告 | 含 `STRICT_TRANS_TABLES` 时长字段/越界年份会整批失败（D10、D11） |
| V09 ★ | 隔离级别 + `FOR UPDATE` 行锁 | `pytest tests/test_borrow_tx.py -k concurrent -v` | 8 线程抢 1 册：**恰好 1 成功** | 若 ≥2 成功 → 防超卖失效，我得改成乐观锁 + 唯一约束兜底 |
| V10 | 事务回滚 | `spike1 [6]`、`pytest -k midway_failure` | 回滚后无残留 | autocommit 行为与预期不符 → 调 `db.py` 连接参数 |
| V11 | `INSERT IGNORE` / `GREATEST` / `ROUND` | 导入与借还用例 | 都能用 | 任一不支持 → 对应 SQL 改写，贴报错即可 |
| V12 | 索引元数据语法 | `pytest tests/test_index_effect.py -k exists -v` | 三种探测至少一种能列出 `vi_book` | 都不支持 → 改用 seekdb 专用视图写法 |
| V13 | `EXPLAIN` 结构 | 看 `tests/out/index_evidence.json` 的 `explain` | 能看出扫描类型/索引名 | 结构不同 → 报告里"索引生效"的证据形式要换 |
| V14 | 外键是否强制 | 见下方验证脚本 | 插入不存在的 `book_id` 被拒 | 不强制 → 报告"完整性约束"措辞要弱化 |
| V15 ★ | `CREATE USER` / `GRANT` | `spike2` | 全 OK，且 `lib_reader` 直连 `DELETE FROM books` 被数据库拒绝 | 不支持 → `USE_ROLE_ACCOUNTS=0`，降级两层证据（不扣分，但报告措辞要改） |
| V16 | OB 租户模型 | `spike2` 连 `lib_reader` 时是否需要 `user@tenant` | 直接 `lib_reader` 可连 | 需要带租户 → `config.py` 的 `DB_ACCOUNT` 要加租户后缀 |
| V17 | 全文索引 + 中文分词 | `spike3` | 至少 `IK` 或 `jieba` 命中非空 | 都不行 → 稳 C 档。**自编译 fork 可能没带词典**，这条最好两个环境都试 |
| V18 | 认证插件 | 首次连接 | 能连上 | 报 `cryptography is required` → `pip install cryptography` |
| V19 | PyMySQL 返回行类型 | 任意查询 | 是 dict（`row["n"]` 能取到） | 若是 tuple → `cursorclass` 没生效，全局取值方式要改 |
| V20 | 并发连接上限 | 跑 V09（8 连接）+ 起 `app.py` 后多开请求 | 不出现 too many connections | 上限太小 → 我改成连接复用 |

### V05 向量索引语法：三种典型报错与处置

`schema.sql` 现在写的是：

```sql
CREATE VECTOR INDEX IF NOT EXISTS vi_book ON books(embedding)
    WITH (distance = cosine, type = hnsw, m = 16, ef_construction = 200);
```

- 报 **`IF NOT EXISTS` 语法错**：告我一声，我去掉这个子句（`init_db.py` 已 try/except，不阻塞导入）。
- 报 **未知参数 `distance`/`type`/`m`/`ef_construction`**：贴报错整句，并跑 `SHOW CREATE TABLE books;`、
  `SHOW INDEX FROM books;`（若支持）回传，我按你这版的参数名改。
- 报 **`VECTOR` 未定义**：最坏情况，说明连的不是 seekdb 或走了 MySQL 模式租户。先 `SELECT VERSION();` 确认。

> 向量索引创建失败**不会让系统挂**：检索退化成全量精确扫描，结果仍正确只是慢，代码会打 `[WARN]` 继续跑。
> 但"索引的作用"这条统一要求就没证据了，所以请尽量跑成。

### V09 防超卖：核心加分项，别只回"通过/失败"

`test_concurrent_borrow_no_oversell` 起 8 个线程各建一条连接，同时借同一本库存为 1 的书，
断言：成功数恰好 1、`stock_available=0`、未还记录恰好 1 条。

请回传该用例**完整输出**（含它打印的成功人数/库存/记录数）。两种情况务必说明：
- **≥2 人成功** → `FOR UPDATE` 在你这版没起行锁作用（隔离级别或优化器行为），必须告诉我。
- **全部失败或超时** → 可能是锁等待超时而不是死锁，把错误码一起贴回来。

另外把 `spike1 [2]` 的 `transaction_isolation` 记进回传：OceanBase 系常见 `READ-COMMITTED`，
MySQL 常见 `REPEATABLE-READ`。这个值要写进报告环境说明，和代码口径一致。

### V12/V13 索引证据的形式

报告第 4 节"说明索引的作用"打算用两样证据：索引清单里有 `vi_book`（V12）+ `EXPLAIN` 前后对比（V13）。
如果 `EXPLAIN` 输出结构和预期不同，把 `index_evidence.json` 的 `explain` 原样贴回来，我改成适合你版本的写法。
兜底是"有无索引的耗时对比表"：

```bash
SEEKDB_INDEX_REBUILD=1 python -m pytest tests/test_index_effect.py -k on_off -v
# 库里至少 200 行数据，否则用例自己 skip
# 产物 tests/out/index_ab.json：without/with 耗时 + 两侧执行计划
```

### V14 外键强制性验证

```bash
python - <<'PY'
import config, db
c = db.connect("admin", autocommit=True)
cur = c.cursor()
cur.execute("USE " + config.DB["database"])
sql = ("INSERT INTO borrow_records(book_id,reader_id,borrow_date,due_date,status) "
       "VALUES (999999,1,CURDATE(),CURDATE(),'borrowed')")
try:
    cur.execute(sql)
    print("[V14] 外键未强制：插进去了，记得手工删掉这行")
except Exception as e:
    print("[V14] 外键生效，已拒绝：", e)
PY
```

---

## 3. 数据集导入注意点（D01–D15）

### 3.1 数据从哪来

- **D01｜数据集不在这个交接包里**（体积 + 第三方许可，`.gitignore` 已排除 `data/*.csv`）。
- **D02｜数据来源与许可**：百度飞桨 AI Studio 数据集 **#79571「中文图书分类数据集」**，许可 **CC BY**：
  <https://aistudio.baidu.com/datasetdetail/79571>
- **D03｜下载需要登录**百度账号。期望文件名 `chinese_book_classification.csv`。
- 放置位置任选一种（优先级从高到低）：
  1. `SEEKDB/data/chinese_book_classification.csv`（推荐，`config.py` 会自动找到）
  2. `export SEEKDB_BOOK_CSV=/abs/path/xxx.csv`
  3. `python init_db.py --csv /abs/path/xxx.csv`（或 `BOOK_CSV=... bash run.sh`）
- 如果你手上是别版本的导出（列名不同、甚至是 `.tsv`），先做 D04 再往下跑，别硬导。

### 3.2 导入前必做的列名核对（D04）

```bash
python - <<'PY'
import csv, io, sys
p = sys.argv[1] if len(sys.argv) > 1 else "data/chinese_book_classification.csv"
with io.open(p, encoding="utf-8-sig", newline="") as f:
    r = csv.DictReader(f)
    cols = r.fieldnames or []
    rows = [next(r, None) for _ in range(3)]
print("列名:", cols)
for i, x in enumerate(rows):
    if x: print("样例行", i, {k: (v[:40] if v else v) for k, v in x.items()})
PY
```

代码 `init_db.py` 的 `COL_ALIASES` 认识这些别名（大小写、中英文都做了归一）：

| 目标字段 | 认识的列名 |
|---|---|
| title | `title` / 书名 / 标题 / `book_name` / `name` |
| author | `author` / 作者 / 著者 / `authors` |
| publisher | `publisher` / 出版社 / 出版单位 |
| summary | `summary` / 简介 / 内容简介 / `desc` / `description` / `abstract` |
| category | `category` / 分类 / 类别 / `class` / `label` |
| pub_year | `pub_year` / 出版年 / 年份 / `year` / `publish_year` |
| isbn | `isbn` / `ISBN` / 书号 |

**把上面脚本的输出贴回来**。列名不在表里我不补映射，导入会变成"有效记录 0 条"或大量字段为空——
那种情况下检索效果差不是模型问题，是数据映射问题，白白浪费一轮。

### 3.3 数据集本身的已知缺陷（代码已兜底，但报告要写）

| # | 事实 | 代码怎么处理 | 你需要做什么 |
|---|---|---|---|
| D05 | **没有 ISBN 列** | `md5(title+author)` 生成稳定合成值，前缀 `NO-ISBN-`，只为满足 `uk_isbn` 去重 | 报告里必须写"ISBN 为合成值，非真实书号"（README 第十五节已列） |
| D06 | 同名同作者会撞 `uk_isbn` | 用 `INSERT IGNORE`，重复行被丢弃 | 核对：`CSV 行数` vs `导入后 books 行数`。差很多（>10%）就说数据重复率高，回传两个数 |
| D07 | `summary` 大量为空 | 拼接文本时**跳过缺失字段**，不填空格（`embedder.build_text`） | 统计空摘要占比：见下方 SQL；这直接影响检索质量，报告要有一句说明 |
| D08 | `category` 是文本不是编号 | 导入时归并成 `categories` 表再回填 `category_id`，是真外键 | 跑 V14 确认外键强制；类别数请回传 |
| D09 | 没有库存/借阅数据 | 库存用 `md5(title)%4+1` 合成（1–4 册），另造 12 条借阅样例含 1 条逾期 | **这是演示用模拟数据**，报告与答辩都要讲明，别让人以为是真实业务数据 |
| D10 | 出版年格式不统一（"2003年"/"2003-01"） | 正则抓 4 位数字，抓不到就写 NULL | 若出现年份越界报错（`SMALLINT` 上限 32767），贴报错，我加范围钳制 |
| D11 | 书名/摘要可能超长 | `title` 截断 255、`isbn` 截断 20、类别名截断 64 | 严格模式下若报 `Data too long`，贴报错（`author`/`publisher` 目前**没截断**，可能是第一个撞的点） |

D07 的统计（顺手取证，报告要用）：

```sql
SELECT COUNT(*) AS n,
       SUM(summary IS NULL OR summary = '') AS no_summary,
       COUNT(DISTINCT category_id) AS cats
FROM books;
```

### 3.4 规模、耗时与顺序（别一上来就全量）

| 步骤 | 命令要点 | 耗时（CPU 参考） | 目的 | 产物能不能进报告 |
|---|---|---|---|---|
| 1 | `--limit 3000 --fake-embed` | 1–2 分钟 | 验管线：建库/建表/批量插入/建索引/借还事务 | **不能**，伪向量检索结果无意义 |
| 2 | `--limit 5000`（真实模型） | 5–10 分钟 | 验语义质量：抽查 Query 是否命中合理 | 可以，但要说清样本量 |
| 3 | `--limit 50000`（真实模型） | 20–40 分钟 | 报告口径规模（系统定义上限 5 万） | 可以，这是最终数据 |
| 4 | `SEEKDB_INDEX_REBUILD=1 pytest -k on_off` | 数分钟 | 索引 AB 对比 | 可以，报告第 4 节表格 |
| 5 | `python demo.py` | 秒级 | LIKE / 全文 / 语义 三方对比 | 可以，报告"智能"的量化证据 |

- **D12｜每步都要 `--reset`**（或确认表为空）：伪向量数据留在库里，后面真实模型只 `INSERT IGNORE` 追加，
  会因为 ISBN 撞车而**不更新向量**，于是库里混着两套向量，检索质量诡异且极难排查。
  这是最容易浪费半天的一类问题，规则就一条：**换 embed 模式必须 `--reset`**。
- **D13｜判断当前库里是真是假**：没法从 `embedding_status` 区分（都写 `done`）。
  最实用的判据是拿"讲讲明朝财政改革的书籍"查一下——伪向量会返回一堆无关书名。

### 3.5 模型与环境

- **D14｜模型固定**：`BAAI/bge-small-zh-v1.5`**，**512 维不可改**（`schema.sql` 里 `VECTOR(512)` 写死，
  换模型必须 `--reset` 重灌整库）。想换模型先跟我确认。
- **D15｜首次跑真实模型要联网下载权重**（约 100MB）。国内网络建议：
  ```bash
  export HF_ENDPOINT=https://hf-mirror.com
  # 或者手工把权重放到 ~/.cache/huggingface/hub/models--BAAI--bge-small-zh-v1.5/
  ```
- 模型下载不了时 `init_db.py` 不会硬失败，而是**自动降级成伪向量**并打印
  `[embedder] 模型不可用，自动降级为伪向量`。**看到这行就别继续往下取证了**，  先把网络问题解决，否则报告数字全是假的（见 D12）。
- 默认 CPU 推理（`embedder.encode` 没传 device）。有 GPU 想加速的话先告诉我，加个 `device` 开关，别自己改。
- `requirements.txt` 会带上 `sentence-transformers`，可能顺带装 torch（几百 MB）。磁盘紧张就先只装
  `PyMySQL fastapi uvicorn pytest pandas`，用 `--fake-embed` 完成第 1 步。

### 3.6 编码与文件格式

- 读取用 `encoding="utf-8-sig"`，能容忍 BOM。若你的 CSV 是 **GBK**，导入会抛 `UnicodeDecodeError`：
  ```bash
  iconv -f GBK -t UTF-8 in.csv > out.csv
  ```
- CRLF 无所谓（Python csv 处理）。但分隔符若不是逗号（TSV）要告诉我，加个 `--sep`。
- 别用 Excel 打开后再另存为 CSV —— 常把书名里的逗号/引号弄坏，也会把长数字列改写成科学计数法。
  需要看数据用 `head -3`、`csvlook` 或 pandas。

### 3.7 数据卫生提醒

- CSV 里有空行 / 无标题行会被过滤掉（`init_db.py` 只保留 `title` 非空的记录），
  日志会打印"读到 N 行原始记录 / 有效记录 M 条"，两个数都请回传。
- **不要**把数据集或 `tests/out/` 提交进 git（`.gitignore` 已排除）。
- 数据集是 CC BY，参考文献里要注明出处（报告已有，若你换了别的数据集必须告诉我，口径要重对）。

---

## 4. 回传格式（复制这一段填，省得来回追问）

```text
【环境】
OS / 是否 WSL2        : 
python -V             : 
依赖版本              : pip freeze | grep -Ei "pymysql|fastapi|uvicorn|sentence|torch"
实例来源              : 源码编译 seekdb-fork（commit ______） / 官方 docker 镜像（tag ______）
SeekDB VERSION()      : 
sql_mode              : 
character_set_database: 
max_allowed_packet    : 
transaction_isolation : 

【数据集】
CSV 路径              : 
列名清单              : 
原始行数 / 有效记录数  : 
导入后 books 行数      : 
空 summary 行数        : 
类别数                : 

【核实结论】（写 通过 / 失败 + 报错原文 / 未做 + 原因）
V04 VECTOR 读写       : 
V05 向量索引创建      : 
V06 APPROXIMATE 检索  : 
V09 并发防超卖        : 成功人数 = ____，最终库存 = ____，未还记录 = ____
V10 事务回滚          : 
V12 可用的索引查询语法 : SHOW INDEX / SHOW VECTOR INDEX / information_schema / 都不行
V13 EXPLAIN 可读      : 
V14 外键强制          : 
V15 GRANT 可用        : 
V17 分词器            : IK / jieba / 都不行
pytest 结果           : ____ passed, ____ skipped, ____ failed

【附件】/tmp/v_*.log、tests/out/*.json
```

---

## 5. 别做的事

| 别做 | 原因 |
|---|---|
| 别在 Windows 侧跑主流程 | SeekDB 无 Windows 原生服务端；`run.sh`/`ensure.sh` 也是 bash。在 Linux/WSL2 里跑 |
| 别手工逐条粘 `schema.sql` | 索引段有先后依赖（向量索引要在数据入库后建），交给 `init_db.py` 执行 |
| 别改 `EMBED_DIM` 或换 embedding 模型 | `VECTOR(512)` 与模型绑死，换模型等于重建整库。要换先跟我说 |
| 别把 `--fake-embed` 的任何数字写进报告 | 伪向量检索结果无意义。`demo.py` 和测试都会打印当前模式，注意看 |
| 别 commit / push | 本作业代码由我统一提交；**不要往 `Hexa5586/seekdb-fork` 提 PR**，那是数据库源码仓库，不是作业仓库 |
| 别 `rm -rf build/dev-instance/run` | 那下面有数据目录。pid 残留只删 `run/seekdb.pid` 这一个文件（`ensure.sh` 已经这么做） |
| 别在 SQL 脚本里改 root 口令 | 若改用 Docker 部署，官方要求用环境变量 `ROOT_PASSWORD`，SQL 里改无效 |
| 别把 CSV / `tests/out/` 塞进 git | 许可与体积原因，`.gitignore` 已排除 |

---

## 6. Linux 侧高频报错速查（`README.md` 第十三节之外的）

| 报错 | 真实原因 | 处置 |
|---|---|---|
| `ModuleNotFoundError: No module named pymysql` | venv 没激活 / 没装 | `source .venv/bin/activate && pip install -r requirements.txt` |
| `RuntimeError: cryptography is required for sha256_password` | OB 系认证插件 | `pip install cryptography`（V18） |
| `bash: ./ensure.sh: Permission denied` | 解压后丢了执行位 | `bash ensure.sh`，或 `chmod +x *.sh` |
| `bash: /usr/bin/env\r: bad interpreter` | 脚本被 Windows 换行污染 | `sed -i 's/\r$//' ensure.sh run.sh`（用 zip 传一般不会，git checkout 开了 autocrlf 会） |
| `(1045) Access denied for user 'root'@'localhost'` | 实例是 Docker 起的且设了 `ROOT_PASSWORD` | `export SEEKDB_PASSWORD=...`；不要写进文件提交 |
| `(1049) Unknown database 'semantic_lab'` | 全新库 | 本包已处理：`spike1 [1b]` / `init_db.py` 会自动建库。若仍出现，说明你拿的是旧包 |
| `(1064) You have an error in your SQL syntax ... VECTOR` | 连的不是 seekdb，或走了 MySQL 模式租户 | `SELECT VERSION();` 先确认实例身份（V01） |
| `packet too large` / `max_allowed_packet` | 单条批量 INSERT 过大 | `SEEKDB_CHUNK=50 python init_db.py ...`（V07） |
| `Data too long for column 'author'` | 严格模式 + 脏数据 | 贴报错，我在 `init_db.py` 加字段截断（D11） |
| `(2003) Can't connect to MySQL server` | 实例没起 / 端口不是 2881 | `bash ensure.sh`；确认 `PORT`；跨机器访问要 `SEEKDB_HOST` |
| `Unknown system variable 'transaction_isolation'` | OB 老版叫 `tx_isolation` | `spike1 [2]` 会显示 `?`，把整行贴回来即可，不影响主流程 |
| `RuntimeError: 加载 BAAI/bge-small-zh-v1.5 失败` | 模型下载不了 | `export HF_ENDPOINT=https://hf-mirror.com`，或先只跑 `--fake-embed`（**别把降级后的结果当真实结果**，见 3.5） |
| `[conftest] SeekDB 未就绪` 且用例全 skip | 只起了服务，库/表/数据还没建 | 按第 1 节顺序：spike1 → init_db → pytest |

---

## 7. 我最想先拿到的三样东西

如果时间紧，**这三样优先**，其余可以后面补：

1. `spike1` 全文输出（含 `[2]` 的参数行）—— 决定 SQL 方言要不要改；
2. `pytest -v` 全文 —— 尤其并发防超卖那个用例的实际数字（V09）；
3. 数据集列名 + 三个行数（原始 / 有效 / 入库）—— 决定 D05/D06/D11 要不要加处理。

拿到这三样我就能判断：是"改几行 SQL 参数名"（大概率，10 分钟量级），
还是"某条能力（GRANT / 全文 / 行锁）在你这版不可用，要降级并在报告里改口径"（也能当天处理）。
真正麻烦的只有一种：`VECTOR` 类型本身不认——那就得回到"连的到底是不是编译出来的 seekdb"这个问题上。

---

_本文档是交接用的核查清单，不是代码的一部分；提交作业时可放在仓库里作为附录，也可以只发同事。_

