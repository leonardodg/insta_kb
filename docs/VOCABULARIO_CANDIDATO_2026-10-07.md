# Vocabulário candidato — categoria / tags / tipo (para revisão)

Task 4 de [`docs/ai-plans/2026-10-07-classificador-decisao-systemone.md`](ai-plans/2026-10-07-classificador-decisao-systemone.md).
Gerado em 2026-10-07 com `scripts/extrair_vocabulario.py` (saída bruta
reproduzível rodando o script) + pesquisa de taxonomia de referência
(IAB Content Taxonomy 3.0). **Isto é proposta, não decisão** — os clusters
abaixo são julgamento de produto meu, não normalização mecânica; o que o
script devolve é só a frequência normalizada por acento/caixa.

> **Atualização 2026-10-08, com evidência de duas rodadas de comparação**
> (`docs/COMPARACAO_SYSTEMONE_2026-10-08.md` e `-v2.md`): dois ajustes
> corrigidos nesta revisão, os dois confirmados olhando os documentos reais
> no banco, não só teoria —
>
> 1. **`energia` saiu de `financas` e foi pra `casa`.** Os 6 documentos reais
>    (ids 1645/2637/2644/2658/2659/2664) são sobre energia solar residencial
>    (telhado, placa solar, conta de luz) — nada a ver com finanças.
> 2. **Tags fundidas por sinônimo** (`tech`/`tecnologia`, `ingles`/`idiomas`,
>    `ia`/`ai`, `vegan`/`vegano`, `saude`/`saudavel`/`healthy`,
>    `cozinha`/`culinaria`/`cooking`/`food`/`foodie` → `comida`) **e três
>    removidas** (`dicas`, `tutorial`, `aprendizagem`/`aprendizado`/
>    `educacao`): medido que o modelo dizia "sim" pra essas em 42-56% dos
>    documentos enquanto o ground truth só as usava em 8-10% — não é
>    sinônimo, é tag de FORMATO ("isto é uma dica") que é quase sempre
>    verdade numa base de conhecimento pessoal, então não discrimina nada.
>    Com os dois ajustes, precisão de tags subiu de ~15-16% pra 36-43%
>    (ver `scripts/simular_fusao_tags.py` para a simulação, confirmada
>    depois com uma rodada real na `-v2`).
> 3. **Achado colateral**: a confusão `saude`↔`receitas` nos dois modelos
>    (docs 3473/3598/3601/3638/3779) são receitas de verdade (mousse de
>    limão, brownie, tapioca) que o `lfm2:24b` antigo categorizou errado
>    como "saude" — ou seja, parte da "acurácia baixa" medida era o ground
>    truth errado, não o modelo novo.

## 1. O que o banco mostra hoje (3.592 documentos)

`categoria` não é coluna própria — vira tag `categoria:<nome>`
(`core/knowledge/ingest.py:105`). 38 valores distintos, já normalizados por
acento/caixa (ex.: "saúde"/"Saúde"/"saude" contam como um só):

| categoria (normalizada) | n |
|---|---|
| receitas | 1426 |
| tecnologia / tech | 217 + 216 |
| ingles | 177 |
| toolsai / toolsdev / dev / devai | 175+82+39+13 |
| healthy | 70 |
| filmes | 63 |
| viagem | 28 |
| security | 19 |
| job / jobs | 18+1 |
| governo | 17 |
| house | 14 |
| course / courses | 13+2 |
| biscoitos / bolinho / pao | 7+7+4 |
| (mais 20 valores com n ≤ 10) | — |

**Achado de qualidade de dado, não corrigir automaticamente**: `biscoitos`,
`bolinho`, `pao` aparecem como **categoria**, quando são subtipo de receita —
sinal de que `categories=` nem sempre foi passado nas chamadas antigas
(sem lista fechada, o modelo inventou a própria categoria). Isso é exatamente
o problema que motivou esta entrega; não escondi do cluster abaixo, listo à
parte para você decidir se remapeia para `tags` em vez de `categoria`.

Tags livres (sem o prefixo `categoria:`/`colecao:`), top 20 de 3.589
distintas — aqui mora a cauda longa que `noul` por tag não cobre sozinho:

receitas(1403), saude(466), cozinha(437), healthy(390), ingles(388),
tecnologia(384), dicas(320), tutorial(305), culinaria(253), cooking(199),
tech(188), dieta(176), ia(166), saudavel(159), linguagem(141), doces(130),
aprendizagem(127), foodie(123), aprendizado(116), seguranca(113).

## 2. Categoria — cluster candidato (proposta, 13 buckets)

Fundindo só por sinônimo óbvio (tech+tecnologia, toolsai+toolsdev+dev+devai,
job+jobs, course+courses) e cruzando com IAB Content Taxonomy 3.0
(Technology & Computing, Food & Drink, Education, Healthy Living, Careers,
Travel) como referência externa, não como substituto do dado real:

| categoria proposta | cobre hoje | n aprox. |
|---|---|---|
| `receitas` | receitas | 1426 |
| `tecnologia` | tecnologia, tech, toolsai, toolsdev, dev, devai, linux, python | ~750 |
| `idiomas` | ingles | 177 |
| `saude` | healthy, healthy (tag) | 70+ |
| `filmes` | filmes | 63 |
| `carreira` | job, jobs, course, courses | 34 |
| `viagem` | viagem | 28 |
| `seguranca` | security | 19 |
| `politica` | governo | 17 |
| `casa` | house | 14 |
| `financas` | bitcoin, energia (ambíguo — revisar) | 8 |
| `ciencias` | ciencias, estudo | 12 |
| `outros` | escape hatch, já existe | — |

**Em aberto para sua revisão**: biscoitos/bolinho/pao (11 docs) — viram tag
"receita-doce"/"receita-pao" em vez de categoria, ou ficam dentro de
`receitas` mesmo? `energia` (6) é "fontes de energia" (ciência) ou "energia
pessoal/produtividade"? Não dá pra saber sem abrir os posts.

## 3. Tags — vocabulário candidato (proposta, top 30 por frequência real)

Diferente de categoria, tag é **multi-rótulo** — não cluster, lista de
candidatas para virar uma pergunta `noul` cada (ver
`systemone.build_tags_questions`, teto de 64 por chamada):

```
receitas, saude, cozinha, healthy, ingles, tecnologia, dicas, tutorial,
culinaria, cooking, tech, dieta, ia, saudavel, linguagem, doces,
aprendizagem, foodie, aprendizado, seguranca, vegan, bolo, desenvolvimento,
educacao, economia, idiomas, food, ai, nutricao, vegano
```

30 candidatas, cabe folgado no teto de 64 — sobra espaço para você acrescentar
tags que não aparecem no top (ex. algo sazonal que ainda não tem volume).
**Note a redundância esperada**: `ingles`/`idiomas`, `ia`/`ai`,
`vegan`/`vegano`, `saude`/`saudavel` são a mesma coisa em grafias diferentes
— reflexo de ser texto livre até hoje. Fundir ou manter os dois como
candidatas separadas (`noul` independente) é decisão sua: manter os dois não
quebra nada, só gasta 2 perguntas em vez de 1.

## 4. Tipo — sem dado real, só a lista já em produção

`describe_image()` já pergunta `tipo` (`infra/llm/client.py:625`), mas
**nenhum call site persiste o valor** — é gerado e descartado. Não há
frequência real para minerar. Vocabulário candidato é a lista que já está
em uso na pergunta mandada ao modelo hoje:

```
receita, dica, infografico, tutorial, noticia, meme, outros
```

Sem dado histórico para validar, esta lista entra como está — se
`systemone.build_tipo_question` virar útil o bastante para passar a
persistir `tipo`, a próxima rodada já terá frequência real pra revisar isto.

## Decisão pendente

Nenhuma lista acima está travada em código ainda. Preciso da sua revisão
das seções 2 e 3 (os pontos "em aberto") antes de virarem `criteria` fixo
no `systemone_decide` (task 6 do plano).
