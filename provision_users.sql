-- =====================================================================
--  权限证据链第三层：数据库账号级 GRANT
--  答辩现场演示（用 lib_reader 账号直连 pymysql，绕过整个应用层）：
--      DELETE FROM books WHERE id = 1;
--  期望：数据库直接返回权限错误 —— 证明"不是仅前端限制"。
--
--  ⚠ 本文件是否可用由 spikes/spike2_grant.py 在 W1 验证。
--    若 seekdb 单机版不支持 CREATE USER / GRANT，删掉本文件即可，
--    dao.py 的服务端鉴权（第二层）仍然成立，报告中如实说明降级。
-- =====================================================================

CREATE USER IF NOT EXISTS 'lib_reader' IDENTIFIED BY 'lib_reader_pwd';

GRANT SELECT ON semantic_lab.books        TO 'lib_reader';
GRANT SELECT ON semantic_lab.categories   TO 'lib_reader';
GRANT SELECT ON semantic_lab.borrow_records TO 'lib_reader';
-- 读者只能新增借阅（借书），不能改库存、不能删图书
GRANT INSERT ON semantic_lab.borrow_records TO 'lib_reader';

-- 注意：不授予 books / readers 的 UPDATE 与 DELETE。
-- 库存扣减由管理员角色经 dao 层以 admin 账号执行，读者借书走的是
-- 存储过程/服务端受控路径（见 dao.py 的 borrow() 注释）。

FLUSH PRIVILEGES;
