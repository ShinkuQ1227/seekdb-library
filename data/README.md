# 数据准备

期末代码不会自动下载数据集，请把它放到本目录（或任意位置后用 `--csv` 指定）。

## 用的哪份数据

「中文图书分类数据集」，百度飞桨 AI Studio 数据集编号 **79571**，
许可 **CC BY**（可商用需署名，报告参考文献里已注明出处）。

- 地址：<https://aistudio.baidu.com/datasetdetail/79571>
- 期望文件名：`chinese_book_classification.csv`
- 放置位置：`SEEKDB/data/chinese_book_classification.csv`（本目录，已被 .gitignore 排除）
  或直接 `python init_db.py --csv /your/path/xxx.csv`，或 `export SEEKDB_BOOK_CSV=...`

## 字段映射

`init_db.py` 的 `COL_ALIASES` 做了中英文列名兼容（title/书名、author/作者、
publisher/出版社、category/分类、pub_year/出版年、isbn/ISBN）。
**数据集里没有 ISBN**：缺列时脚本会用 `md5(title+author)` 生成稳定的合成 ISBN，
仅用于满足 `uk_isbn` 唯一约束做去重，报告里要写明"ISBN 为合成值，非真实书号"。

## 体积与耗时参考

| 行数 | 模式 | 大致耗时（CPU，bge-small-zh-v1.5） | 用途 |
|---|---|---|---|
| 3000 | `--fake-embed` | 1~2 分钟 | 验证管线，结果不可进报告 |
| 20000 | 真实模型 | 10 分钟量级 | 索引对比实验的最低可用规模 |
| 50000 | 真实模型 | 20~40 分钟量级 | 报告口径（系统定义上限） |

首次跑真实模型要联网下载权重（约 100MB）；离线机器请先手工放好
`~/.cache/huggingface` 或用 `--fake-embed` 只验流程。

## 不进仓库的原因

数据集有第三方许可，且 5 万行含向量后的派生文件体积不适合放在 git 里。
复现方式是"给脚本 + 给下载地址 + 给一条命令"，见 `../README.md` 第三节。
