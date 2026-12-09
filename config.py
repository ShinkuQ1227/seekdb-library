# -*- coding: utf-8 -*-
"""
全局配置。所有可调项集中在此，便于答辩时说明"系统定义"边界。
真实环境参数一律支持环境变量覆盖，不要把密码写进仓库。
"""
import os

def _env(key, default):
    return os.environ.get(key, default)

# ---------------------------------------------------------------- 数据库连接
# SeekDB 单机版默认监听 2881，兼容 MySQL 协议，因此直接用 pymysql。
# 中期用 obclient 子进程抓 stdout 的做法已废弃（见 README「为什么换掉 obclient」）。
DB = {
    "host":     _env("SEEKDB_HOST", "127.0.0.1"),
    "port":     int(_env("SEEKDB_PORT", "2881")),
    "user":     _env("SEEKDB_USER", "root"),
    "password": _env("SEEKDB_PASSWORD", ""),
    "database": _env("SEEKDB_DB", "semantic_lab"),
    "charset":  "utf8mb4",
}

# 业务角色对应的数据库账号（权限证据链的第三层，见 spike2 验证其可用性）。
# 若 seekdb 单机版不支持 CREATE USER/GRANT，dao 层鉴权仍然成立，此项留空即可降级。
DB_ACCOUNT = {
    "admin":  {"user": _env("SEEKDB_ADMIN_USER", "root"),
               "password": _env("SEEKDB_ADMIN_PASSWORD", "")},
    "reader": {"user": _env("SEEKDB_READER_USER", "lib_reader"),
               "password": _env("SEEKDB_READER_PASSWORD", "lib_reader_pwd")},
}

# ---------------------------------------------------------------- 向量与模型
EMBED_MODEL = _env("SEEKDB_EMBED_MODEL", "BAAI/bge-small-zh-v1.5")
EMBED_DIM   = 512          # 由模型决定，建表 VECTOR(512) 必须与此一致，不可改
BATCH_SIZE  = 256          # 批量 encode 的条数
TOP_K_MAX   = 100          # ANN 查询 LIMIT 上限，防止把整表拉回

# APPROXIMATE 检索要求 ORDER BY 中的距离表达式与 SELECT 中完全一致。
# 中期实测：把 512 维查询向量以字面量内联进 SQL 最稳妥（该字符串由本程序
# 从 float 列表格式化而来，不含任何外部输入，无注入风险）。
VECTOR_INLINE = _env("SEEKDB_VECTOR_INLINE", "1") == "1"

# ---------------------------------------------------------------- 业务规则
BORROW_DAYS      = int(_env("SEEKDB_BORROW_DAYS", "30"))    # 借期
RENEW_DAYS       = int(_env("SEEKDB_RENEW_DAYS", "14"))     # 续借延长
DEFAULT_MAX_BORROW = 5                                      # 默认借阅上限

# ---------------------------------------------------------------- 数据规模
# 系统定义里承诺的规模上限，写进报告也要守住这个数
DATA_SCALE_LIMIT = 50000
BOOK_CSV_CANDIDATES = [
    _env("SEEKDB_BOOK_CSV", ""),
    "data/books.csv",
    "../data/chinese_book_classification.csv",
    "chinese_book_classification.csv",
]

# ---------------------------------------------------------------- 功能档位
# C 档（保底）：HYBRID_ENABLED=False，不建全文索引，不做混合检索
# B 档（推荐）：HYBRID_ENABLED=True，加 IK 全文索引与三方对比实验
# 与阶段性报告保持一致：报告里只承诺语义检索，全文检索写的是"计划扩展对比实验"
HYBRID_ENABLED = _env("SEEKDB_HYBRID", "0") == "1"

# 是否启用数据库账号级权限（权限证据链第三层，见 provision_users.sql）。
# spike2 验证 GRANT 可用后置 True；不可用则置 False，dao 层鉴权仍成立。
USE_ROLE_ACCOUNTS = _env("SEEKDB_ROLE_ACCOUNTS", "0") == "1"

# 演示账号（init_db.py 写入 readers 表；口令只存散列，明文不入库）
SEED_ACCOUNTS = [
    ("赵管理员", "admin",  "13800000001", 99),
    ("许读者",   "reader", "13800000002", 5),
    ("崔读者",   "reader", "13800000003", 5),
]
SEED_DEFAULT_PWD = "seekdb2026"
