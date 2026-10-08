# Design — `ig_import_post` nunca autentica no Instagram

- **Data:** 2026-10-08
- **Status:** aprovado pelo usuário (brainstorming → design → aprovado)
- **Branch:** `fix/ig-import-no-auth-call` (worktree `../insta_kb-ig-import-no-auth`)
- **Contexto:** `ig_import_post` foi testado com um post real
  (`https://www.instagram.com/reels/DeHkYTpRpaO/`) e falhou com
  `429 Too many requests` do Instagram, disparado dentro de
  `ig_sync.make_client()` (validação interna do `login_by_sessionid`),
  **antes** de qualquer coisa ser publicada na fila. Usuário identificou o
  problema de fundo: cada chamada de `ig_import_post` autentica uma sessão
  nova no Instagram, sem nenhum pacing entre chamadas sucessivas —
  diferente do worker, que autentica uma vez e respeita
  `IG_WORKER_MIN_INTERVAL` (90s) entre posts. Rodar `ig_import_post`
  várias vezes em sequência fura completamente essa disciplina de
  rate-limit.

## Decisão

`ig_import_post` **nunca fala com o Instagram**, autenticado ou não.
Publica uma mensagem "fina" direto na fila e deixa o worker (que já tem
pacing/retry/DLQ) resolver tudo — exatamente como mensagens de
`ig_sync_saved` já funcionam, só que sem ter passado por uma listagem
prévia.

### Como resolver o `ig_pk` sem logar

`Client.media_pk_from_url(url)` do instagrapi é **puro e local** pra
links normais (`/p/...`, `/reels/...`): decodifica o shortcode via
`InstagramIdCodec.decode`, sem nenhuma chamada de rede. Só pra links
`/share/p/...` ele faz uma requisição — mas usa `self.public` (sessão
HTTP pública do instagrapi, sem login), não a sessão autenticada.
Portanto: `services/ig_import.py` passa a instanciar um
`instagrapi.Client()` **sem login** (sem `make_client()`, sem
`IG_SESSIONID`) só pra chamar `.media_pk_from_url(url)`. Zero chamada
autenticada, zero risco de rate-limit, nessa etapa.

### Mensagem publicada (contrato novo)

```python
{
    "ig_pk": pk,              # resolvido sem login, como acima
    "media_type": "unknown",  # placeholder -- nunca lido em lugar algum do
                               # pipeline hoje (confirmado: classify_file()
                               # decide pela extensão do arquivo baixado,
                               # não por este campo). Existe só pra passar
                               # a validação de schema (REQUIRED_KEYS).
    "url": url,
    "title": None,
    "caption": None,
    "owner_username": None,
    "collection_name": None,
    "status": "queued",
    "force": forcar,
    "write_vault": gerar_markdown,
    "manter_download": manter_download,
}
```

### `import_post` (fluxo completo)

1. Resolve `pk` via `Client()` sem login. Falha → `ErrResult`, nada
   publicado (mesmo contrato de hoje).
2. Sem `forcar`: consulta `db.get_document_by_ig_pk(pk)` — **isso já era
   só uma query no Postgres**, nunca tocou o Instagram; continua igual.
   Se existir, devolve `reused=True` sem publicar.
3. Publica a mensagem fina com `priority=IMPORT_PRIORITY`. Devolve
   `{"ok": True, "queued": True, "ig_pk": pk, "reused": False}` na hora.

### O que o worker ganha (pra não perder dado)

`workers/media_download.default_download` já chama
`client.media_info(pk)` (pelo caminho autenticado) pra decidir o que
baixar. Essa mesma resposta (`info`) passa a alimentar também os campos
de engajamento (`likes`/`views`/`comment_count`/`duration_seconds`/
`published_at`) no dict de retorno (`dl`) — zero chamada nova, só
aproveitando o que já é buscado. A extração (`getattr(info, "like_count",
None)` etc.) é a MESMA lógica hoje duplicada dentro de
`ig_sync.to_messages` — vira uma função pura compartilhada,
`ig_sync.engagement_fields(media) -> dict`, chamada pelos dois lugares.

`workers/ig_worker.process_message` passa a ler esses campos com
fallback `dl.get("likes") or message.get("likes")` (mesmo padrão já
usado pra `legenda`/`caption`) — post de lote usa o que já veio na
mensagem (resolvido na listagem); post importado por link usa o que o
worker acabou de buscar no download. `published_at` precisa de um
cuidado de tipo: `dl` carrega um `datetime` direto (do objeto `Media`,
no mesmo processo); `message` carrega uma `str` ISO (passou por JSON na
fila). `process_message` decide com `isinstance` antes de parsear.

### Bônus aprovado: `title` no progresso

Hoje, sem a mensagem fina, `ig_get_progress` mostraria `title: null`
pra posts importados por link (ele lê `message["title"]`, nunca
atualizado). Como o worker já tem a legenda real em `dl["caption"]`
depois do download, `process_message` passa a fazer
`message["title"] = message.get("title") or clean_title(primeira_linha_da_legenda)`
assim que `dl` chega, SE `message["title"]` ainda for `None` -- mutação
no mesmo dict que `_on_work` repassa pra `record_progress`, sem precisar
mudar a assinatura de nada.

## Testes (TDD)

- `tests/test_services_ig_import.py`: reescrever os testes que hoje
  simulam `client.media_info`/`to_messages` -- o novo `_resolve_message`
  só decodifica o link (sem mock de rede/autenticação nenhum) e monta a
  mensagem fina. Casos: link válido monta mensagem com os campos certos;
  link inválido devolve erro sem publicar; idempotência (`reused`)
  continua funcionando igual (não muda, já era só DB); `forcar` continua
  publicando mesmo existindo.
- `tests/test_infra_instagram_ig_sync.py`: novo teste pro helper
  `engagement_fields(media)` isolado; `to_messages` continua testado
  igual (comportamento não muda, só a implementação interna).
- `tests/test_infra_downloader_media_download.py` (criar se não
  existir -- confirmar nome exato do arquivo de teste de
  `media_download.py` primeiro): `default_download` inclui os campos de
  engajamento em `dl` quando `media_info` os tem; ausentes (fallback
  yt-dlp, sem `info`) não quebra, só ficam ausentes.
- `tests/test_workers_ig_worker.py`: `process_message` com engajamento
  só em `dl`, só em `message`, nos dois, e em nenhum -- confirma o
  fallback nas 4 combinações. Teste novo pro backfill de `title` a partir
  de `dl["caption"]` quando `message["title"]` é `None`. Teste pro
  `published_at` chegando como `datetime` (de `dl`) vs `str` ISO (de
  `message`).

## Fora de escopo

- Qualquer mudança no caminho de `ig_sync_saved`/listagem em lote --
  comportamento idêntico ao de hoje.
- Resolver os 18 posts já na DLQ (decisão separada, já registrada).
- Alterar `IG_WORKER_MIN_INTERVAL` ou qualquer outra config -- já
  corrigido numa sessão anterior.
