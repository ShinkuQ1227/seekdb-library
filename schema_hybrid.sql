-- =====================================================================
--  B 档附加：中文全文索引（阶段性报告未承诺必做，故独立成文件）
--  官方文档确认 SeekDB 全文索引支持 IK / jieba 中文分词器。
--  启用方式：config.HYBRID_ENABLED = True 且执行本文件。
-- =====================================================================

-- 多列全文索引要求两列字符集一致（均为 utf8mb4，见 schema.sql）
CREATE FULLTEXT INDEX IF NOT EXISTS ft_book
    ON books(title, summary) WITH PARSER IK;
