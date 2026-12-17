-- Fase 2A, depois do pg_restore. Rodar como SUPERUSER, no database insta_kb:
--   docker exec -i "$PG_CONTAINER" psql -U "$PG_SUPER" -d insta_kb -v ON_ERROR_STOP=1 < sql/02_grants.sql
-- Idempotente (pode rodar de novo).
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO insta_kb_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO insta_kb_ro;
-- Tabelas criadas no futuro pela dona (migrations) também ficam legíveis.
ALTER DEFAULT PRIVILEGES FOR ROLE insta_kb IN SCHEMA public
  GRANT SELECT ON TABLES TO insta_kb_ro;
