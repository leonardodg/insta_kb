-- Fase 2A, passo "roles e database". Rodar como SUPERUSER do Postgres
-- compartilhado, conectado ao database `postgres`:
--   docker exec -i "$PG_CONTAINER" psql -U "$PG_SUPER" -d postgres -v ON_ERROR_STOP=1 < sql/01_roles.sql
-- Sem senhas aqui: elas são definidas depois com \password (prompt
-- interativo; o psql envia só o hash SCRAM, nada vai para log/histórico).
-- Desfazer: sql/99_rollback.sql.

-- Dona do database: usada só pelo serviço `admin` (re-embedding).
CREATE ROLE insta_kb LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
  CONNECTION LIMIT 5;
ALTER ROLE insta_kb SET statement_timeout = '10min';

-- Somente leitura: usada pelo MCP público. Mesmo com o token vazado, não
-- há como escrever no banco por ela.
CREATE ROLE insta_kb_ro LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
  CONNECTION LIMIT 10;
ALTER ROLE insta_kb_ro SET statement_timeout = '5s';
ALTER ROLE insta_kb_ro SET default_transaction_read_only = on;

CREATE DATABASE insta_kb OWNER insta_kb ENCODING 'UTF8' TEMPLATE template0;
-- Ninguém além das duas roles conecta.
REVOKE ALL ON DATABASE insta_kb FROM PUBLIC;
GRANT CONNECT ON DATABASE insta_kb TO insta_kb_ro;

-- pgvector precisa de superuser para CREATE EXTENSION; o dump depois só
-- faz "IF NOT EXISTS".
\connect insta_kb
CREATE EXTENSION IF NOT EXISTS vector;
