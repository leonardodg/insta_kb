# Classificador de decisão (System One) — categoria/tipo/tags via Ollama systemone

## Contexto

Hoje `categoria` e `tipo` são decididos pelo mesmo modelo generativo grande
(`lfm2:24b`, via `infra/llm/client.py:generate_structured` e `describe_image`)
que escreve resumo/tutorial em prosa livre. É uma escolha fechada (vocabulário
conhecido) resolvida com um modelo caro, e ainda precisa de `coerce_categoria`
porque o modelo às vezes responde fora da lista ("Saúde", que não existe no
vocabulário).

O Ollama 0.35+ introduziu `/v1/systemone`: modelos de decisão dedicados
(Laya, Tev1, Nimble) que pontuam `choice`/`noul`/`score` num único forward
pass, sem gerar texto livre. Objetivo desta entrega: usar esse endpoint para
tirar `categoria`, `tipo` e `tags` da responsabilidade do modelo generativo,
testando Tev1 (0,8B/4B) e Nimble (9B) como candidatos.

**Laya descartado**: exige runtime MLX (Apple Silicon), indisponível nesta
máquina Linux/CUDA — `ollama pull laya` falhou com
`this model requires MLX support, but the MLX runtime is not available`.

## Decisões

- **Módulo novo** (`infra/llm/systemone.py`), não uma entrada a mais em
  `PROVIDERS` (`client.py:296`): o contrato de `PROVIDERS` é `str in, str out`
  (chat/generate); systemone é `state + questions → answers` com
  probabilidades. Contratos diferentes não dividem dict (viola Liskov se
  forçado).
- **SOLID aplicado**:
  - **S**: `systemone.py` é um domínio próprio (decisão tipada), igual
    `client.py` já separa "gerar prosa" de "ler tela"/"visão". Não mistura
    com `generate_structured`.
  - **O**: os 3 modelos (tev1:0.8b, tev1:4b, nimble:9b) entram por
    **parâmetro**, não por `if model ==`. Resultado da comparação (task 5)
    decide o default em config, sem editar o cliente.
  - **I**: uma função por tipo de pergunta (`build_categoria_question`,
    `build_tipo_question`, `build_tags_questions`) em vez de um builder único
    genérico — cada chamador usa só o que precisa.
  - **D**: contrato de entrada/saída como `TypedDict` (`SystemOneQuestion`,
    `SystemOneAnswer`) documentado por docstring de campo, não dict solto;
    `systemone_decide` é a única função que fala `httpx` — o resto do código
    depende dela, não da lib.
- **Vocabulário de categoria/tipo/tags**: construído de duas fontes — pesquisa
  de taxonomias comuns em apps de favoritar/organizar conteúdo (Pocket,
  Raindrop, Instapaper) **e** frequência real das tags já geradas pelo
  `lfm2:24b` no banco atual. Lista final fica em `docs/` para revisão do
  usuário antes de virar `criteria` fixo — não é decisão unilateral do código.
- **Tags via `noul`, não `choice`**: tag é multi-rótulo; `choice` escolhe UM
  valor. Cada tag candidata vira uma pergunta `noul` (sim/não), com threshold
  de probabilidade decidindo inclusão. Até 64 perguntas por chamada — a lista
  de tags candidatas tem que caber nisso (ou paginar em mais de uma chamada).
- `coerce_categoria` **continua existindo** como rede de segurança barata,
  mesmo que o `choice` do systemone seja restrito à `criteria` — defesa em
  profundidade, custo zero.

## Tasks

| # | Task | ✅ |
|---|------|----|
| 1 | Settings: `SYSTEMONE_URL`, `SYSTEMONE_TIMEOUT` em `core/settings/config.py` (modelo fica parâmetro explícito, sem default ainda) | ✅ |
| 2 | `infra/llm/systemone.py`: `systemone_decide()`, `build_categoria_question()`, `build_tipo_question()`, `build_tags_questions()`, parser de `choice`/`noul`/`score` | ✅ |
| 3 | Testes `tests/test_infra_llm_systemone.py` (TDD, antes do código de produção): mock de `httpx.post`, payload certo, parse das 3 respostas, erro de modelo ausente/timeout, threshold de tag | ✅ |
| 4 | Vocabulário candidato: pesquisa web (taxonomias de bookmark/content apps) + extração de frequência de tags/categorias do banco → doc de revisão | ✅ |
| 5 | Harness de comparação: tev1:4b vs nimble:9b contra posts já classificados pelo `lfm2:24b` (ground truth) — acurácia de categoria, precisão/cobertura de tags, latência | ✅ |
| 4b | Snapshot "antes": `scripts/snapshot_classificacao.py` exporta categoria/tags atuais (geradas pelo `lfm2:24b`) para `output/`, para comparar com o pós-migração | ✅ |
| 6 | Integração: tirar `categories=`/`tags` de `generate_structured`; nova `core.knowledge.ingest._classificar` decide categoria/tipo/tags via systemone, uma vez, sobre o texto final (não mais por imagem) | ✅ |
| 7 | `_classificar` entra no `gpu_lock` compartilhado (mesmo padrão do Whisper, timeout 1800s) -- nimble:9b usa ~10GB na mesma GPU do render | ✅ |
| 8 | Atualizar `docs/HANDOFF.md` com o modelo escolhido e os números da comparação | ✅ |

## O que mudou

- `src/core/settings/config.py`: `SYSTEMONE_URL`/`SYSTEMONE_TIMEOUT` adicionados.
- `src/infra/llm/systemone.py` (novo): `systemone_decide`, builders de
  `choice` (categoria/tipo) e `noul` (tags), `parse_choice`/`parse_tags`,
  `TypedDict`s do contrato (`SystemOneQuestion`/`*Answer`).
- `tests/test_infra_llm_systemone.py` (novo, 13 casos): TDD completo do
  módulo acima, mock de `httpx.post`.
- `scripts/extrair_vocabulario.py` (novo): minera `categoria:*`/tag livre
  de `documents.tags` (3.592 docs), normalizando por NFKD-fold.
- `docs/VOCABULARIO_CANDIDATO_2026-10-07.md` (novo): proposta de vocabulário
  de categoria (13 buckets), tags (30 candidatas) e tipo (sem dado real,
  lista já em produção) — aguardando revisão do usuário antes de virar
  `criteria` fixo.
- `scripts/avaliar_systemone.py` (novo): harness de comparação tev1:4b vs.
  nimble:9b, rodado de ponta a ponta (48 amostras, ~20 min, fila do ComfyUI
  vazia). Resultado em `docs/COMPARACAO_SYSTEMONE_2026-10-08.md`:

  | modelo | acurácia categoria | precisão tags | cobertura tags | latência categoria | latência tags |
  |---|---|---|---|---|---|
  | tev1:4b | 54% | 18% | 94% | 0.20s | 4.12s |
  | nimble:9b | 60% | 18% | 92% | 0.78s | 17.62s |

  (números de uma rodada de 48 amostras; `docs/COMPARACAO_SYSTEMONE_2026-10-
  08.md` foi sobrescrito depois por uma rodada de 129 -- ver "Continuação
  2026-10-08" abaixo para os números finais, com o vocabulário já corrigido,
  em `-v2.md`)

  **Leitura, não decisão ainda**: os dois ficaram abaixo do que eu
  esperava. Nimble é mais acurado em categoria (60% vs 54%) e bem mais
  lento em tags (17,6s vs 4,1s — 30 perguntas na mesma chamada). A
  precisão de tags (18% nos dois) é o dado mais preocupante: cobertura
  alta (92-94%) + precisão baixa é a assinatura de modelo respondendo
  "sim" demais no `noul` — hipóteses a testar antes de decidir: (a)
  threshold de 0.5 longe demais do ideal para essa tarefa, (b) tags
  candidatas genéricas demais (ex. "tecnologia"/"saude" aplicam-se a
  quase tudo por tangência), (c) `ESTADO_MAX_CHARS=800` cortando contexto
  demais. Acurácia de categoria também pode estar subestimada pelo ruído
  do próprio ground truth (ver nota do relatório). Nenhuma dessas eu testei
  ainda -- fica para quando o usuário voltar.

### Continuação 2026-10-08 (causa raiz achada, decisão de modelo fechada)

Hipótese (b) confirmada, SEM gastar GPU de novo — `scripts/
analisar_systemone_raw.py` (threshold sweep) mostrou que subir o threshold
até 0.9 não resolvia (precisão travava em ~19-21%). `scripts/
simular_fusao_tags.py` isolou a causa real, reaproveitando o `raw` já
coletado:

1. **Sinônimo duplicado** competindo nas 30 candidatas (`tech`/`tecnologia`,
   `ingles`/`idiomas`, `ia`/`ai`, `vegan`/`vegano`, `saude`/`saudavel`/
   `healthy`, `cozinha`/`culinaria`/`cooking`/`food`/`foodie`).
2. **`dicas`/`tutorial`/`aprendizagem`/`aprendizado`/`educacao` são tag de
   FORMATO, não de ASSUNTO** — quase todo post de uma base de conhecimento
   pessoal "ensina uma dica". Base rate do ground truth: 8-10%. Base rate do
   modelo dizendo "sim": 42-56%. Não discriminam nada.

Consertado em `avaliar_systemone.py` (`TAGS_CANDIDATAS` 30→15,
`TAGS_SINONIMOS`/`TAGS_REMOVIDAS` novos) + `energia` remapeado de
`financas` pra `casa` (6 docs reais conferidos no banco — energia solar
residencial, não finanças). Rodada de CONFIRMAÇÃO real (não só simulada,
123 amostras, fila do ComfyUI vazia o tempo todo):

| modelo | acurácia categoria | melhor F1 de tags | latência categoria | latência tags | VRAM |
|---|---|---|---|---|---|
| tev1:4b | 63% | 52% (threshold 0,7) | 0,20s | 1,35s | ~4,5 GB |
| nimble:9b | **70%** | 49% (threshold 0,9) | 0,26s | 1,70s | ~10 GB |

Achado de brinde: a confusão `saude`↔`receitas` (5 docs, os dois modelos
concordam — mousse de limão, brownie, tapioca) é o `lfm2:24b` antigo tendo
categorizado errado, não o modelo novo errando — parte da "acurácia baixa"
original era ruído do próprio ground truth.

**Decisão do usuário: `nimble:9b` em produção**, threshold de tags `0,8`
(equilíbrio entre os 0,9 de melhor F1 e manter cobertura de 83% em vez de
78%). Critério: acurácia de categoria é a métrica principal (nimble +7pp) e
a diferença de latência virou desprezível depois da limpeza de vocabulário
(1,70s vs 1,35s) — o custo real da escolha é só VRAM (~10GB vs ~4,5GB),
aceito dado que a GPU compartilhada (regra 7) já é gerenciada pelo
`gpu_lock`.
- Latência de uma chamada avulsa medida fora do harness (~25-30s) não bateu
  com a latência medida dentro do harness depois de aquecido (0.2-0.8s) --
  o custo alto da primeira chamada é carga do modelo (cold start), não
  limitação por chamada. O bug do driver Nvidia (NVRM 595.91.07 carregado
  vs 595.99.02 em disco, de uma atualização automática em background) é
  real e documentado pelo usuário, mas não parece ter inflado a latência
  medida dentro do harness -- ainda vale reiniciar a máquina em algum
  momento (quebra `nvidia-smi`/`nvidia-persistenced` e impede `docker
  start` de container novo que precise do device GPU).
- `scripts/snapshot_classificacao.py` (novo) + `output/snapshot-
  classificacao-ia-2026-10-08.jsonl`: fotografia de categoria/tags do
  `lfm2:24b` em 3.592 documentos, para comparar "antes x depois" da task 6.

### Tasks 6-7 (integração + gpu_lock), 2026-10-08

**Primeira versão desta seção estava ERRADA** -- eu tinha escrito que
`categories` em produção continuava sendo a lista dinâmica das coleções
do Instagram do usuário (`ig_sync.list_categories`). O usuário corrigiu:
isso nunca foi a intenção certa. Existem vídeos sem nenhuma coleção
associada (categoria ficaria vazia pra eles de novo), e usar nomes de
pasta livres do Instagram como vocabulário reintroduz exatamente o
problema que motivou toda esta entrega -- duplicata/sinônimo sem
controle (a mistura "Receitas"/"receitas"/"colecao:Receitas" já vista na
task 4). **A decisão final do vocabulário é nossa**: existe um padrão
fixo (`CATEGORIA_CANDIDATAS`, os mesmos 13 buckets da comparação, minerado
do histórico + revisado), que vale pra TODO documento sempre -- não um
vocabulário por chamador. Deixar o usuário escolher um subconjunto deste
padrão é possível como feature futura; a lista do que existe pra escolher
continua sendo nossa, não pastas livres do Instagram. Corrigido:
`_category_vocabulary()`/`_categories_cache` removidos de `ig_worker.py`,
`categories` saiu da assinatura de `ingest_text`/`process_message`/
`Ingester` -- `_classificar` não recebe mais parâmetro de vocabulário
nenhum, usa `CATEGORIA_CANDIDATAS` direto (`ig_sync.list_categories`
continua existindo, só não alimenta mais a classificação).

**categoria passa a ser decidida UMA VEZ, sobre o texto final** (não mais
por imagem, antes da emenda) -- corrige de quebra um bug: vídeo nunca
recebia categoria (`_build_video_document` sempre devolvia
`"categoria": None`), só imagem passava pela visão, e só quando tinha
coleção. Agora TODO documento passa por
`core.knowledge.ingest._classificar`, sempre, vocabulário fixo.

Mudanças:
- `infra/llm/client.py`: `generate_structured`/`build_summary_prompt` não
  pedem mais `categories`/`"tags"` (prompt perdeu o campo "tags" e a
  instrução de categoria). `build_vision_prompt`/`describe_image`/
  `parse_vision_reply` simplificados pra só `conteudo_principal` -- visão
  descreve, não classifica mais. `coerce_categoria` continua existindo
  (genérico, reusado agora por `_classificar`).
- `core/knowledge/ingest.py`: `_classificar(texto)` nova -- UMA chamada
  `systemone_decide` com `categoria` + `tipo` + até 15 perguntas `noul` de
  tags, SEMPRE as três, contra `CATEGORIA_CANDIDATAS`/`TIPO_CANDIDATAS`/
  `TAGS_CANDIDATAS` (vocabulário fixo nosso, não um parâmetro do
  chamador), model=`settings.SYSTEMONE_MODEL` (nimble:9b). `tipo` vira tag
  `tipo:<valor>` (mesmo padrão de `categoria:<valor>`), escapando "outros"
  igual já fazia.
- `core/contracts.py`: `DocBuilt` perdeu o campo `categoria`; `Ingester`
  perdeu o parâmetro `categories`.
- `workers/ig_worker.py`: `_build_video_document`/`_build_image_document`/
  `_describe_one_image` não rastreiam mais categoria;
  `_category_vocabulary()`/`_categories_cache` removidos (dead code depois
  da correção); `process_message` não recebe mais `categories`.
- **`gpu_lock`**: `_classificar` entra no lock compartilhado (`held(...,
  timeout=1800)`), mesmo padrão do Whisper em `_default_transcribe` --
  nimble:9b usa ~10GB de VRAM na mesma GPU de 12GB do render. Testado:
  lock acquire/release limpo (sem arquivo preso depois da chamada real).

**Regressão conhecida, aceita**: `core/knowledge/ingest._ingest_markdown_file`
(importação de notas Obsidian) também pedia `"tags"` livres do
`generate_structured` -- com o campo removido do prompt, markdown
importado agora só herda as tags do frontmatter YAML, sem enriquecimento
do modelo grande. Não tem vocabulário/categorias nesse pipeline pra plugar
o systemone (seria uma feature nova, fora do pedido original), então ficou
documentado aqui, não corrigido.

**Teste real** (sem gravar no banco, só a classificação, fila do ComfyUI
vazia):

```python
_classificar(
    "Receita de brownie de chocolate com batata-doce...",
    categorias=["Receitas", "Tecnologia", "Viagem"],
)
# {'categoria': 'Receitas', 'tipo': 'receita',
#  'tags': ['receitas', 'comida', 'doces', 'bolo']}

_classificar(
    "Dica de segurança: use senha forte e ative 2FA em tudo.",
    categorias=["Receitas", "Seguranca"],
)
# {'categoria': 'Seguranca', 'tipo': 'dica',
#  'tags': ['tecnologia', 'seguranca']}
```

## Descobertas

- Laya requer MLX — fora de cogitação em Linux/CUDA (2026-10-07).
- `/v1/systemone` existe desde Ollama 0.35.0 (2026-09-28); container do
  devcontainer local atualizado pelo usuário, download dos modelos em
  andamento no host para montar no volume do container.
- `gpu_lock` hoje só envolve render (ComfyUI) e Whisper — nenhuma chamada do
  `infra/llm/client.py` passa pelo lock. Vale olhar isso na task 7.
- **`categoria` não é coluna própria**: vira tag `categoria:<nome>`
  (`core/knowledge/ingest.py:105`). Isso facilitou a task 4 (os dois vivem
  na mesma coluna `tags`), mas também expõe que a lista fechada nunca foi
  imposta de forma consistente — 38 valores distintos no banco, incluindo
  subtipos de receita (`biscoitos`, `bolinho`, `pao`) usados como categoria.
- **`tipo` nunca foi persistido**: `describe_image()` gera o campo
  (`client.py:783`) mas nenhum call site grava o valor — vocabulário de
  tipo entra na task 4 sem dado histórico para validar, só a lista já
  usada na pergunta ao modelo hoje.
- Query real: 3.592 documentos, 17.783 tags livres (3.589 distintas),
  2.678 valores de `categoria:*` (38 distintos) — ver
  `docs/VOCABULARIO_CANDIDATO_2026-10-07.md`.

## Verificação

Tasks 1–3 (2026-10-07):

```
$ uv run ruff check src/infra/llm/systemone.py tests/test_infra_llm_systemone.py src/core/settings/config.py
All checks passed!

$ uv run pyright src/infra/llm/systemone.py
0 errors, 0 warnings, 0 informations

$ uv run pytest -q
219 passed in 2.74s
```

Tasks 6-7 (2026-10-08):

```
$ uv run ruff check src/ tests/ scripts/
All checks passed!

$ uv run ruff format --check src/ tests/ scripts/
75 files already formatted

$ uv run pyright
0 errors, 0 warnings, 0 informations

$ uv run pytest -q
220 passed in 8.29s
```

## Em aberto

- Pedido do usuário de atualizar a skill `python-quality-standards`
  (`~/.agents/skills/`) ainda sem conteúdo definido — aguardando ele
  especificar o que entra, já que é skill compartilhada entre projetos.
- ✅ Modelo decidido: `nimble:9b` (task 5, confirmado rodando em produção).
- ✅ Vocabulário final: `CATEGORIA_CANDIDATAS`/`TIPO_CANDIDATAS`/
  `TAGS_CANDIDATAS` em `core/knowledge/ingest.py`, fixo nosso (não as
  coleções do Instagram — correção do usuário, ver HANDOFF 2026-10-08).
- Gerador de doc estático pros 15 tools MCP (equivalente ao Swagger que o
  REST já tem) — pedido explicitamente registrado como pendência, não
  construído. Ver HANDOFF 2026-10-08.

## Status final: entregue e validado em produção (2026-10-08)

Rodando o stack completo (`docker compose up api worker mcp`), o worker
processou a fila real e um documento (`ig_pk=3988268325102807487`,
`document_id=3907`) saiu com `categoria:tecnologia`, `tipo:tutorial` e
tags via `nimble:9b`, sem erro. Três bugs reais achados e corrigidos
nesse processo (`keep_alive`, `SYSTEMONE_URL` duplicada, container
`ollama` em versão sem `/v1/systemone`) — detalhes em `docs/HANDOFF.md`.
