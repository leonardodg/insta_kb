-- v2, worker de processamento. Rodar como SUPERUSER, no database insta_kb,
-- DEPOIS de `alembic upgrade head` (tabela ai_usage já existe):
--   docker exec -i "$PG_CONTAINER" psql -U "$PG_SUPER" -d insta_kb -v ON_ERROR_STOP=1 < sql/03_worker_role.sql
-- Idempotente nos GRANTs; o CREATE ROLE falha se a role já existir (ok:
-- comente a linha e rode de novo). Sem senha aqui: \password depois.
-- Desfazer: sql/98_rollback_worker.sql.

-- Lê e escreve DADOS (documents/chunks/embeddings/ai_usage). Não cria nem
-- altera tabela: schema continua sendo só da dona (migrations via `admin`).
CREATE ROLE insta_kb_rw LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
  CONNECTION LIMIT 5;
ALTER ROLE insta_kb_rw SET statement_timeout = '60s';

GRANT CONNECT ON DATABASE insta_kb TO insta_kb_rw;
GRANT USAGE ON SCHEMA public TO insta_kb_rw;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO insta_kb_rw;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO insta_kb_rw;
-- Tabelas/sequências criadas no futuro pela dona (migrations) também.
ALTER DEFAULT PRIVILEGES FOR ROLE insta_kb IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO insta_kb_rw;
ALTER DEFAULT PRIVILEGES FOR ROLE insta_kb IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO insta_kb_rw;
-- A role de leitura do MCP também enxerga ai_usage (02_grants já cobre
-- tabelas futuras; isto garante caso a migration tenha rodado antes).
GRANT SELECT ON ALL TABLES IN SCHEMA public TO insta_kb_ro;
