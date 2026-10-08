# Design — `ig_import_post`/`ig_import_status`: import de post por link

- **Data:** 2026-10-08
- **Status:** aprovado pelo usuário (brainstorming → design → implementado)
- **Contexto:** plano `~/.claude/plans/humble-crunching-lightning.md`,
  branch `feature/ig-import-post` (worktree `../insta_kb-ig-import-post`).
  Usuário pediu uma tool nova para importar UM post do Instagram por link
  (fora da varredura em lote de "salvos") e receber o documento/arquivo
  resultante.

## Decisões (brainstorming)

| Pergunta | Decisão |
|---|---|
| Síncrono ou assíncrono? | **Assíncrono, via fila.** A primeira versão era síncrona (rodava download→transcrição→classificação→grava na própria chamada MCP). Descartada ao mapear `infra/gpu_lock`: é um mutex de arquivo sem fila nem prioridade — "quem pegar primeiro" — então uma chamada síncrona competiria pela GPU com o `ig-worker` e podia ficar pendurada minutos sem nenhum aviso. |
| Fura a fila ou entra no fim? | **Fura, com prioridade nativa do RabbitMQ** (`x-max-priority` na fila + `priority` na mensagem). Alternativa descartada: uma segunda fila dedicada só pra isso — resolveria sem tocar `ig.saved`, mas exigiria mudar o laço de consumo do `ig-worker` em produção (`channel.start_consuming()` → teria que checar duas filas) por um ganho equivalente. |
| Classificador precisa de ajuste pra post sem coleção? | **Não.** `core.knowledge.ingest._classificar` já roda sempre, pra todo documento, contra o vocabulário fixo do projeto — nunca dependeu de coleção do Instagram. |
| Duplicado (mesmo `ig_pk`)? | Idempotente por padrão (devolve o documento existente, não publica nada); `forcar=True` publica mesmo existindo. |
| Markdown/download opcionais? | Dois campos por chamada (`gerar_markdown`/`manter_download`), viajando na mensagem da fila até o worker — não são config global. |
| `VAULT_PATH` vazio = pular silenciosamente? | **Não, decisão do usuário:** troca de *default* em `core/settings/config.py` (`""` → `"output/vault"`), vale pro sistema inteiro (worker + toda ingestão), não só esta tool. Mais simples que um fallback específico ou uma segunda variável de config. |

## Arquitetura

`ig_import_post(url, forcar, gerar_markdown, manter_download)`:
1. Resolve `ig_pk` via `ig_sync.make_client().media_pk_from_url(url)` +
   `media_info(pk)`, reaproveitando `ig_sync.to_messages` (mesmo mapeamento
   da varredura em lote) — nenhuma lógica de parsing de `Media` duplicada.
2. Sem `forcar`: consulta `db.get_document_by_ig_pk` — se existir, devolve
   os dados do documento (`reused=True`) sem publicar nada.
3. Senão: publica 1 mensagem em `ig.saved` com `priority=IMPORT_PRIORITY`
   (10) e os campos `force`/`write_vault`/`manter_download` embutidos.
   Devolve `{"ok": true, "queued": true, "ig_pk": ...}` na hora.

O `ig-worker` processa exatamente como já processava (`process_message` —
**zero mudança de assinatura**), só que agora lê três campos opcionais da
mensagem: `force` (reprocessa mesmo com `document_exists`), `write_vault`
(repassado pro `meta` de `ingest_text`), `manter_download` (decide, por
mensagem, se `discard_media` apaga a mídia — função extraída de
`_discard_media`, que continua regida só pela env var global
`IG_DELETE_AFTER_INGEST` quando a mensagem não especifica nada).

`ig_import_status(ig_pk)` existe porque o processamento roda fora do
processo (ou agente) que chamou `ig_import_post` — sem ela não haveria
como saber se/quando terminou. Limitação conhecida: só distingue `done`
(documento existe) de `pending` (não existe ainda) — não diferencia "na
fila" de "processando" de "caiu na DLQ"; `ig_queue_status`/`dead > 0` é o
sinal indireto de falha.

## Migração de infraestrutura pendente

A fila `ig.saved` já existe em produção sem `x-max-priority` e com
mensagens pendentes — RabbitMQ rejeita redeclarar uma fila existente com
argumentos diferentes. Deploy requer esvaziar o backlog
(`ig_queue_status` → `ready: 0`), apagar a fila, então subir o código novo
(detalhe completo no plano e no `HANDOFF.md`).

## Fora de escopo (ver tasks registradas no HANDOFF)

- Bugfix `capa.jpg` não apagado por `IG_DELETE_AFTER_INGEST`.
- Persistir metadados de engajamento (creator/views/likes/comments/
  duration/data de publicação) — hoje só `source_url`/`transcription_text`
  chegam ao banco.
