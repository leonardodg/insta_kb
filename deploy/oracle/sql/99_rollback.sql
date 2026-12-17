-- DESFAZ a Fase 2A no Postgres compartilhado (apaga o database insta_kb e
-- as roles insta_kb, insta_kb_ro e, se existir, insta_kb_rw da v2). Não
-- toca em nenhum outro database. Rodar como SUPERUSER no database
-- `postgres`, com os containers insta-kb-mcp e insta-kb-worker PARADOS:
--   docker exec -i "$PG_CONTAINER" psql -U "$PG_SUPER" -d postgres -v ON_ERROR_STOP=1 < sql/99_rollback.sql
DROP DATABASE IF EXISTS insta_kb WITH (FORCE);
DROP ROLE IF EXISTS insta_kb_rw;
DROP ROLE IF EXISTS insta_kb_ro;
DROP ROLE IF EXISTS insta_kb;
