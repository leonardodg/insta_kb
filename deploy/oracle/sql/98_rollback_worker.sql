-- DESFAZ só a v2 (role do worker), sem tocar nos dados nem nas roles da v1.
-- Rodar como SUPERUSER no database insta_kb, com o worker PARADO:
--   docker exec -i "$PG_CONTAINER" psql -U "$PG_SUPER" -d insta_kb -v ON_ERROR_STOP=1 < sql/98_rollback_worker.sql
-- A tabela ai_usage sai com `alembic downgrade 86ae1c999810` (serviço admin).
ALTER DEFAULT PRIVILEGES FOR ROLE insta_kb IN SCHEMA public
  REVOKE ALL ON TABLES FROM insta_kb_rw;
ALTER DEFAULT PRIVILEGES FOR ROLE insta_kb IN SCHEMA public
  REVOKE ALL ON SEQUENCES FROM insta_kb_rw;
DROP OWNED BY insta_kb_rw;
DROP ROLE IF EXISTS insta_kb_rw;
