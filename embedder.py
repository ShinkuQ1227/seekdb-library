# -*- coding: utf-8 -*-
"""
文本编码模块：中文图书元数据 -> 512 维向量。

模型 BAAI/bge-small-zh-v1.5（与中期一致，不可随意换：换了维度就要重建表）。
CPU 推理即可，中期已验证。

两种模式：
  encode()       真实模型。首次运行会下载权重（约 100MB），需联网。
  encode_fake()  确定性伪向量，用于在没有模型/没有网络的环境下
                 把"建库-入库-检索-借还"全流程跑通。
                 ⚠ 伪向量检索结果无意义，只能验证管线，不可用于报告数据。
                 init_db.py 的 --fake-embed 开关走这条路，README 已注明。
"""
import hashlib
import math

import config

_model = None
_model_failed = False


def _get_model():
    global _model, _model_failed
    if _model is not None:
        return _model
    if _model_failed:
        raise RuntimeError("sentence-transformers 模型不可用，请改用 --fake-embed")
    try:
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer(config.EMBED_MODEL)
        return _model
    except Exception as e:                                  # noqa: BLE001
        _model_failed = True
        raise RuntimeError(
            f"加载 {config.EMBED_MODEL} 失败：{type(e).__name__}: {e}\n"
            f"离线环境下请用 init_db.py --fake-embed 先跑通全流程。") from e


def build_text(title, author=None, summary=None, category=None):
    """
    拼接编码文本。中期已确立此策略，报告第3节①照此描述，改动要同步报告。

    数据集存在字段缺失（无摘要/无出版社），此处定义 fallback：
    缺失字段直接跳过，不填空格，避免噪声 token 拉低相似度。
    """
    parts = [str(title).strip()]
    if author:
        parts.append(f"作者{str(author).strip()}")
    if category:
        parts.append(f"类别{str(category).strip()}")
    if summary:
        s = str(summary).strip()
        # 摘要过长会稀释标题权重，截断到 200 字
        parts.append(s[:200])
    return "。".join(p for p in parts if p)


def encode(texts):
    """批量编码，返回 list[list[float]]，每条长度 EMBED_DIM。"""
    if isinstance(texts, str):
        texts = [texts]
    if not texts:
        return []
    m = _get_model()
    vecs = m.encode(
        list(texts),
        batch_size=config.BATCH_SIZE,
        normalize_embeddings=True,   # 归一化后余弦距离与内积等价，检索更稳
        convert_to_numpy=True,
        show_progress_bar=False,
    )
    return [[float(x) for x in row] for row in vecs]


def encode_one(text):
    return encode([text])[0]


def encode_fake(texts):
    """
    确定性伪向量：对文本做 md5，展开成 EMBED_DIM 维并归一化。
    相同文本 -> 相同向量，因此"重复入库""更新后重算"等逻辑仍可被测试。
    但语义相似度不存在，检索结果不可用于报告。
    """
    if isinstance(texts, str):
        texts = [texts]
    out = []
    for t in texts:
        seed = hashlib.md5(t.encode("utf-8")).digest()
        vals = []
        for i in range(config.EMBED_DIM):
            b = seed[i % len(seed)]
            vals.append((b / 255.0) - 0.5 + (0.01 * math.sin(i + seed[0])))
        norm = math.sqrt(sum(v * v for v in vals)) or 1.0
        out.append([v / norm for v in vals])
    return out


def encode_safe(texts, fake=False):
    """统一入口。fake=True 或模型不可用时走伪向量。"""
    if fake:
        return encode_fake(texts)
    try:
        return encode(texts)
    except RuntimeError:
        print("[embedder] 模型不可用，自动降级为伪向量（检索结果无意义）")
        return encode_fake(texts)
