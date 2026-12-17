-- Contagens para comparar com a T0 (origem: 3998|16207|16207 e 10145608
-- caracteres). Rodar com qualquer uma das roles, no database insta_kb.
\pset footer off
SELECT (SELECT count(*) FROM documents)  AS documents,
       (SELECT count(*) FROM chunks)     AS chunks,
       (SELECT count(*) FROM embeddings) AS embeddings;
SELECT sum(length(chunk_text)) AS chunk_chars FROM chunks;
SELECT model, count(*) FROM embeddings GROUP BY model ORDER BY model;
SELECT version_num FROM alembic_version;
