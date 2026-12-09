# -*- coding: utf-8 -*-
"""
基础设施：连接工厂、异常体系、向量字面量格式化。

本模块不含任何业务规则，也不含任何 SQL 语句 —— 所有 SQL 都在 dao.py，
这是为了满足统一要求"关键数据库操作不得仅通过前端限制权限或校验输入，
应在服务端／数据库操作层落实检查"而做的分层（见 README 架构图）。
"""
import hashlib
import hmac
import itertools

import pymysql
import pymysql.cursors

import config


# =====================================================================
#  异常体系 —— 对应统一要求"必须实现异常处理"列出的六类，逐类命名，
#  答辩时可以按类演示，不用解释"这个 error 属于哪种"。
# =====================================================================
class LibError(Exception):
    """所有业务异常的基类。app 层统一捕获后转成用户可见提示。"""
    kind = "internal"

    def __init__(self, msg, **ctx):
        super().__init__(msg)
        self.msg = msg
        self.ctx = ctx


class InvalidInput(LibError):
    """① 非法输入：空值、超长、类型错、枚举白名单外"""
    kind = "invalid_input"


class DuplicateOp(LibError):
    """② 重复操作：重复入库、重复借阅、重复归还"""
    kind = "duplicate"


class PermissionDenied(LibError):
    """③ 无权限操作：角色不允许该操作，或试图访问他人数据"""
    kind = "permission_denied"


class BizConflict(LibError):
    """④ 业务约束冲突：库存不足、超出借阅上限、有未归还记录不可删"""
    kind = "biz_conflict"


class NotFound(LibError):
    """⑤ 数据不存在：目标 id 不存在，或存在但当前角色无权可见"""
    kind = "not_found"


class StepFailed(LibError):
    """⑥ 关键步骤失败：事务中途异常，已 ROLLBACK，库状态未变动"""
    kind = "step_failed_rolled_back"


# =====================================================================
#  连接
# =====================================================================
def connect(role="admin", **over):
    """
    按角色选择数据库账号 —— 权限证据链第三层。

    role='admin'  用 root/管理员账号，具备 books 写权限
    role='reader' 用 lib_reader 账号，无 books UPDATE/DELETE 权限

    若 spike2 证明 seekdb 单机版不支持账号级 GRANT，把 config.DB_ACCOUNT
    两项配成同一个账号即可降级，dao 层鉴权不受影响。
    """
    acct = config.DB_ACCOUNT.get(role, config.DB_ACCOUNT["admin"])
    params = dict(config.DB)
    params["user"] = acct["user"]
    params["password"] = acct["password"]
    params.update(over)
    params.setdefault("autocommit", False)          # 事务由 dao 显式控制
    params.setdefault("cursorclass", pymysql.cursors.DictCursor)
    params.setdefault("connect_timeout", 10)
    try:
        return pymysql.connect(**params)
    except Exception as e:                                  # noqa: BLE001
        # 全新环境常见 1049 Unknown database：semantic_lab 还没建
        # （建库由 init_db.py / spike1 负责）。降级为"连上服务端但不选库"，
        # 否则 spike1 第一步就误报"连不上"，掩盖真正的方言问题。
        code = e.args[0] if getattr(e, "args", None) else None
        if code == 1049 and params.get("database"):
            print(f"[db] 数据库 {params['database']} 尚不存在，"
                  f"已按不选库方式连接（建库交给 init_db.py）。")
            params.pop("database")
            return pymysql.connect(**params)
        raise


def ping():
    """快速探活，供 run.sh / README 自检使用。返回 (ok, detail)。"""
    try:
        c = connect("admin", autocommit=True)
        with c.cursor() as cur:
            cur.execute("SELECT VERSION() AS v")
            v = cur.fetchone()["v"]
        c.close()
        return True, v
    except Exception as e:                                  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


# =====================================================================
#  向量字面量
# =====================================================================
def vec_literal(vec):
    """
    把 float 列表格式化成 SeekDB 的向量字面量 '[0.1,0.2,...]'。

    为什么不用 %s 参数化：APPROXIMATE 检索要求 ORDER BY 中的距离表达式
    与 SELECT 列中的表达式在优化器看来是同一个表达式，中期用 obclient 内联
    字面量已验证可行，参数化占位符在部分版本会被视为不同表达式。
    安全性：本函数输入只来自本程序生成的 float 列表或固定模型输出，
    不接受任何用户输入，不存在注入面。
    """
    if len(vec) != config.EMBED_DIM:
        raise InvalidInput(
            f"向量维度 {len(vec)} 与建表 VECTOR({config.EMBED_DIM}) 不一致")
    return "[" + ",".join(f"{float(x):.7f}" for x in vec) + "]"


def parse_vec(s):
    """反向：把库中取出的向量字符串解析回 list[float]。"""
    if isinstance(s, (list, tuple)):
        return list(s)
    return [float(x) for x in str(s).strip().lstrip("[").rstrip("]").split(",") if x != ""]


# =====================================================================
#  口令散列（服务端校验，前端不接触明文）
# =====================================================================
def hash_pwd(pwd, salt="seekdb-lib"):
    return hmac.new(salt.encode(), (pwd or "").encode("utf-8"), hashlib.sha256).hexdigest()


def verify_pwd(pwd, stored_hash):
    if not stored_hash:
        return False
    return hmac.compare_digest(hash_pwd(pwd), stored_hash)


# =====================================================================
#  小工具
# =====================================================================
_id_gen = itertools.count(1)


def next_demo_id():
    """给测试数据用的自增 id（不依赖数据库）。"""
    return next(_id_gen)
