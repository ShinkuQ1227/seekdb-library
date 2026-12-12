-- =====================================================================
--  Schema v2 · 基于SeekDB的智能图书馆管理系统
--  数据库：semantic_lab（沿用中期已存在的库名）
--  字符集：全库统一 utf8mb4 —— 多列全文索引要求各列字符集一致，
--          中期未建全文索引所以没暴露，这里提前规避（见规划第三节）。
--
--  对应统一要求：
--    "设计至少 3 张存在实际关联的业务表，自行编写 SQL 建表语句"
--    本文件共 4 张关联表：categories <- books -> borrow_records -> readers
--
--  执行方式：python init_db.py   （不要手工逐条粘贴，索引段有依赖顺序）
-- =====================================================================

CREATE DATABASE IF NOT EXISTS semantic_lab;

-- ---------------------------------------------------------------------
-- 1. 类别表
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS categories (
  id    INT PRIMARY KEY,
  name  VARCHAR(64) NOT NULL COLLATE utf8mb4_bin,
  UNIQUE KEY uk_cat (name)
) DEFAULT CHARSET = utf8mb4;

-- ---------------------------------------------------------------------
-- 2. 图书表
--    embedding 与业务字段同表存储：向量随行增删改，天然不存在
--    "业务改了向量没改"的结构性脱节（答辩要点，见规划第二节3）。
--    NOT NULL 是建向量索引的前提；导入流程保证每行先算出向量再插入。
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS books (
  id               INT PRIMARY KEY AUTO_INCREMENT,
  title            VARCHAR(255) NOT NULL,
  author           VARCHAR(128),
  publisher        VARCHAR(128),
  category_id      INT,
  pub_year         SMALLINT,
  isbn             VARCHAR(20) NOT NULL,
  summary          TEXT,
  -- 数据级权限：读者只能检索/借阅 public 馆藏（见规划第二节2 第4条）
  visibility       ENUM('public','internal') NOT NULL DEFAULT 'public',
  stock_total      INT NOT NULL DEFAULT 0,
  stock_available  INT NOT NULL DEFAULT 0,
  embedding        VECTOR(512) NOT NULL,
  -- 批量导入/重算进度；借还事务不等待向量计算（见规划第八节风险表）
  embedding_status ENUM('pending','done','failed') NOT NULL DEFAULT 'pending',
  UNIQUE KEY uk_isbn (isbn),
  KEY idx_author (author),
  KEY idx_cat (category_id),
  CONSTRAINT fk_book_cat FOREIGN KEY (category_id) REFERENCES categories(id)
) DEFAULT CHARSET = utf8mb4;

-- ---------------------------------------------------------------------
-- 3. 读者表（含角色，满足"至少区分两类实际业务角色"）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS readers (
  reader_id   INT PRIMARY KEY AUTO_INCREMENT,
  name        VARCHAR(64) NOT NULL,
  phone       VARCHAR(20),
  role        ENUM('admin','reader') NOT NULL DEFAULT 'reader',
  max_borrow  INT NOT NULL DEFAULT 5,
  -- 口令散列在服务端校验，前端不接触明文（"不得仅前端限制"的第一层）
  pwd_hash    CHAR(64)
) DEFAULT CHARSET = utf8mb4;

-- ---------------------------------------------------------------------
-- 4. 借阅记录表
--    status 用枚举字符串而非布尔：要能表达"逾期"和"丢失"
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS borrow_records (
  id          INT PRIMARY KEY AUTO_INCREMENT,
  book_id     INT NOT NULL,
  reader_id   INT NOT NULL,
  borrow_date DATE NOT NULL,
  due_date    DATE NOT NULL,
  return_date DATE,
  -- status 用枚举语义的字符串而非布尔：要能表达"逾期"和"丢失"。
  -- 注意：SeekDB v1.4.1 的复合索引在以 ENUM 为第二列时会报 1210，
  -- 故此处用 VARCHAR(16) 承载同样的取值域（取值由 dao 层校验）。
  status      VARCHAR(16) NOT NULL DEFAULT 'borrowed',
  KEY idx_reader_status (reader_id, status),
  KEY idx_book (book_id),
  CONSTRAINT fk_borrow_book   FOREIGN KEY (book_id)   REFERENCES books(id),
  CONSTRAINT fk_borrow_reader FOREIGN KEY (reader_id) REFERENCES readers(reader_id)
) DEFAULT CHARSET = utf8mb4;

-- =====================================================================
--  索引段（单独执行：必须在建表之后，且向量索引建议在数据入库之后建，
--  边插边建 HNSW 会显著拖慢导入）
--
--  作用说明已同步写入报告第4节，答辩用 EXPLAIN 前后对比验证：
--    uk_isbn          防重复入库 + 等值定位
--    idx_author       按作者检索避免全表扫描
--    idx_cat          按类别过滤 + 与 categories 连接
--    idx_reader_status 覆盖最高频查询 WHERE reader_id=? AND status=?
--    idx_book         某本书的借阅历史
--    vi_book          Top-K 语义检索免于 5 万行全量算距离
--    ft_book          中文分词关键词检索（B 档，见 schema_hybrid.sql）
-- =====================================================================
-- 向量索引不在此处创建：schema.sql 在导入前执行，而 HNSW 应在数据入库后
-- 再由 init_db.build_vector_index() 创建（边插边建会显著拖慢导入）。
-- 定义见下方注释，实际执行语句见 init_db.py build_vector_index()。
-- CREATE VECTOR INDEX IF NOT EXISTS vi_book
--     ON books(embedding)
--     WITH (distance = cosine, type = hnsw, m = 16, ef_construction = 200);
