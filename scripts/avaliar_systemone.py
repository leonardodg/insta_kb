#!/usr/bin/env python3
"""Harness de comparação: tev1:4b vs nimble:9b em categoria/tags, contra o
que o `lfm2:24b` já decidiu no banco (ground truth = concordância com o
histórico, não "verdade absoluta" -- o histórico tem o próprio problema que
motivou esta entrega, ver docs/VOCABULARIO_CANDIDATO_2026-10-07.md §1).

Task 5 de docs/ai-plans/2026-10-07-classificador-decisao-systemone.md.

**Não roda sozinho em paralelo com um render do ComfyUI** -- mesma GPU de
12 GB (regra 7 do CLAUDE.md do minimax-video-factory). Checar
`curl localhost:8188/queue` antes.

tev1:0.8b fica de fora: só `tev1:4b` e `nimble:9b` foram baixados
(`ollama list`, 2026-10-07).

Uso: `uv run python scripts/avaliar_systemone.py [--sample 60]`
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import text  # noqa: E402

from infra.db import get_session  # noqa: E402
from infra.llm import systemone  # noqa: E402

# -- Vocabulário candidato (docs/VOCABULARIO_CANDIDATO_2026-10-07.md) --

CATEGORIA_CANDIDATAS = [
    "receitas",
    "tecnologia",
    "idiomas",
    "saude",
    "filmes",
    "carreira",
    "viagem",
    "seguranca",
    "politica",
    "casa",
    "financas",
    "ciencias",
    "outros",
]

# Mapa do valor BRUTO (normalizado) de categoria:* no banco -> bucket
# candidato. Fundido só por sinônimo óbvio (seção 2 do doc de vocabulário);
# tudo que não está aqui cai em "outros", igual o resto do código já trata
# o que foge do vocabulário fechado (client.coerce_categoria).
CATEGORIA_PARA_BUCKET = {
    "receitas": "receitas",
    "tecnologia": "tecnologia",
    "tech": "tecnologia",
    "toolsai": "tecnologia",
    "toolsdev": "tecnologia",
    "dev": "tecnologia",
    "devai": "tecnologia",
    "linux": "tecnologia",
    "python": "tecnologia",
    "ingles": "idiomas",
    "healthy": "saude",
    "filmes": "filmes",
    "job": "carreira",
    "jobs": "carreira",
    "course": "carreira",
    "courses": "carreira",
    "viagem": "viagem",
    "security": "seguranca",
    "governo": "politica",
    "house": "casa",
    "bitcoin": "financas",
    # "energia" foi remapeado de "financas" pra "casa" em 2026-10-08: os 6
    # docs reais (1645/2637/2644/2658/2659/2664) são sobre energia SOLAR
    # residencial (telhado, placa solar, conta de luz), não finanças --
    # confirmado conferindo o título de cada um no banco.
    "energia": "casa",
    "ciencias": "ciencias",
    "estudo": "ciencias",
}

# Rodada 1 (2026-10-08, 30 candidatas) deu precisão de 15-16% mesmo subindo
# o threshold até 0.9 -- a causa não era threshold, eram dois problemas
# achados analisando scripts/simular_fusao_tags.py sobre o raw coletado:
#
# 1. Sinônimo duplicado competindo (tech/tecnologia, ingles/idiomas, ia/ai,
#    vegan/vegano, saude/saudavel/healthy, cozinha/culinaria/cooking/food/
#    foodie) -- fundir já subiu a precisão pra ~22-31%.
# 2. "dicas"/"tutorial"/"aprendizagem" são quase universalmente verdadeiros
#    neste corpus (base rate do ground truth 8-10%, mas o modelo disse "sim"
#    em 42-56% dos docs) -- não discriminam nada, porque quase todo post de
#    uma base de conhecimento pessoal "ensina uma dica". Removidas por não
#    serem sobre ASSUNTO, só sobre FORMATO. Com os dois ajustes, simulação
#    offline subiu a precisão pra 36-43% (ver docs/COMPARACAO_SYSTEMONE_
#    2026-10-08.md). TAGS_SINONIMOS funde na coleta (não só na avaliação),
#    pra esta rodada perguntar só o rótulo fundido de verdade.
TAGS_CANDIDATAS = [
    "receitas",
    "tecnologia",
    "idiomas",
    "ia",
    "vegano",
    "saude",
    "comida",
    "linguagem",
    "doces",
    "seguranca",
    "bolo",
    "desenvolvimento",
    "economia",
    "nutricao",
    "dieta",
]

# tag ORIGINAL (como está salva em documents.tags) -> rótulo candidato atual.
# Usado pra computar `tags_esperadas` corretamente: sem isto, um doc com a
# tag antiga "tech" nunca contaria como positivo pra "tecnologia".
TAGS_SINONIMOS = {
    "tech": "tecnologia",
    "ingles": "idiomas",
    "ai": "ia",
    "vegan": "vegano",
    "saudavel": "saude",
    "healthy": "saude",
    "cozinha": "comida",
    "culinaria": "comida",
    "cooking": "comida",
    "food": "comida",
    "foodie": "comida",
}
# Removidas de vez (não viram ground truth nem pergunta): format, não assunto.
TAGS_REMOVIDAS = {"dicas", "tutorial", "aprendizagem", "aprendizado", "educacao"}

MODELOS = ["tev1:4b", "nimble:9b"]
ESTADO_MAX_CHARS = 800  # material é só contexto pra decisão, não precisa do doc inteiro
THRESHOLD_PADRAO = (
    0.5  # compatibilidade com o relatório antigo; o raw permite recalcular
)


def norm(s: str) -> str:
    """Mesma normalização de scripts/extrair_vocabulario.py."""
    decomposed = unicodedata.normalize("NFKD", s.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c)).strip()


@dataclass
class Amostra:
    doc_id: int
    estado: dict[str, str]
    categoria_esperada: str
    tags_esperadas: set[str]


@dataclass
class RegistroBruto:
    """Uma amostra avaliada por um modelo, com a probabilidade BRUTA --
    não o threshold já aplicado. Sem isto, trocar de threshold exige rodar
    os modelos de novo (o que esta rodada existe pra evitar)."""

    doc_id: int
    modelo: str
    categoria_esperada: str
    categoria_prevista: str | None
    categoria_probabilidades: dict[str, float]
    tags_esperadas: list[str]
    tags_noul: dict[str, float]  # tag candidata -> probabilidade de "sim"


@dataclass
class Metricas:
    modelo: str
    categoria_acertos: int = 0
    categoria_total: int = 0
    categoria_latencias: list[float] = field(default_factory=list[float])
    tags_vp: int = 0  # verdadeiro positivo
    tags_fp: int = 0  # falso positivo
    tags_fn: int = 0  # falso negativo
    tags_latencias: list[float] = field(default_factory=list[float])
    falhas: int = 0

    @property
    def categoria_acuracia(self) -> float:
        if not self.categoria_total:
            return 0.0
        return self.categoria_acertos / self.categoria_total

    @property
    def tags_precisao(self) -> float:
        denom = self.tags_vp + self.tags_fp
        return self.tags_vp / denom if denom else 0.0

    @property
    def tags_cobertura(self) -> float:
        denom = self.tags_vp + self.tags_fn
        return self.tags_vp / denom if denom else 0.0


def coletar_amostras(limite: int) -> list[Amostra]:
    """Documentos com categoria mapeável e texto para servir de `state`."""
    consulta = (
        "select id, tags, coalesce(summary, transcription_text, '') as texto "
        "from documents "
        "where tags is not null and coalesce(summary, transcription_text, '') != '' "
        "order by id desc"
    )
    session = get_session()
    try:
        linhas = session.execute(text(consulta)).all()
    finally:
        session.close()

    amostras: list[Amostra] = []
    contagem_por_bucket: Counter[str] = Counter()
    por_bucket_max = max(2, limite // len(CATEGORIA_CANDIDATAS))

    for linha in linhas:
        if len(amostras) >= limite:
            break
        doc_id: int = linha.id
        tags_brutas: list[str] = linha.tags or []
        texto: str = linha.texto or ""

        categoria_bruta: str | None = next(
            (
                t[len("categoria:") :]
                for t in tags_brutas
                if t.lower().startswith("categoria:")
            ),
            None,
        )
        if categoria_bruta is None:
            continue
        bucket = CATEGORIA_PARA_BUCKET.get(norm(categoria_bruta), "outros")
        if bucket == "outros":
            continue  # cauda longa ambígua (ver doc) -- não vira ground truth
        if contagem_por_bucket[bucket] >= por_bucket_max:
            continue
        contagem_por_bucket[bucket] += 1

        prefixos_fora = ("categoria:", "colecao:")
        tags_livres = {
            TAGS_SINONIMOS.get(norm(t), norm(t))
            for t in tags_brutas
            if not t.lower().startswith(prefixos_fora)
        } - TAGS_REMOVIDAS
        amostras.append(
            Amostra(
                doc_id=doc_id,
                estado={"conteudo": texto[:ESTADO_MAX_CHARS]},
                categoria_esperada=bucket,
                tags_esperadas=tags_livres & set(TAGS_CANDIDATAS),
            )
        )
    return amostras


def avaliar(amostras: list[Amostra], modelo: str, m: Metricas) -> list[RegistroBruto]:
    """Chama categoria + tags para cada amostra, acumula métricas com
    threshold 0.5 (compatibilidade com o relatório de sempre) E devolve o
    registro bruto de cada amostra, pra permitir recalcular com outro
    threshold sem rodar o modelo de novo."""
    pergunta_categoria = systemone.build_categoria_question(CATEGORIA_CANDIDATAS)
    perguntas_tags, chave_para_tag = systemone.build_tags_questions(TAGS_CANDIDATAS)
    brutos: list[RegistroBruto] = []

    for amostra in amostras:
        inicio = time.monotonic()
        resultado_cat = systemone.systemone_decide(
            state=amostra.estado,
            questions={"categoria": pergunta_categoria},
            model=modelo,
        )
        m.categoria_latencias.append(time.monotonic() - inicio)

        inicio = time.monotonic()
        resultado_tags = systemone.systemone_decide(
            state=amostra.estado, questions=perguntas_tags, model=modelo
        )
        m.tags_latencias.append(time.monotonic() - inicio)

        categoria_prevista: str | None = None
        categoria_probs: dict[str, float] = {}
        if resultado_cat["ok"]:
            respostas_cat: dict[str, Any] = resultado_cat["answers"]
            categoria_prevista = systemone.parse_choice(respostas_cat, "categoria")
            resposta_cat = cast("dict[str, Any]", respostas_cat.get("categoria") or {})
            categoria_probs = dict(resposta_cat.get("probabilities") or {})
            m.categoria_total += 1
            if categoria_prevista == amostra.categoria_esperada:
                m.categoria_acertos += 1
        else:
            m.falhas += 1

        tags_noul: dict[str, float] = {}
        if resultado_tags["ok"]:
            respostas_tags: dict[str, Any] = resultado_tags["answers"]
            for chave, tag in chave_para_tag.items():
                resposta = cast("dict[str, Any]", respostas_tags.get(chave) or {})
                tags_noul[tag] = float(resposta.get("noul", 0.0))
            preditas = {tag for tag, p in tags_noul.items() if p > THRESHOLD_PADRAO}
            m.tags_vp += len(preditas & amostra.tags_esperadas)
            m.tags_fp += len(preditas - amostra.tags_esperadas)
            m.tags_fn += len(amostra.tags_esperadas - preditas)
        else:
            m.falhas += 1

        brutos.append(
            RegistroBruto(
                doc_id=amostra.doc_id,
                modelo=modelo,
                categoria_esperada=amostra.categoria_esperada,
                categoria_prevista=categoria_prevista,
                categoria_probabilidades=categoria_probs,
                tags_esperadas=sorted(amostra.tags_esperadas),
                tags_noul=tags_noul,
            )
        )
    return brutos


def formatar_relatorio(amostras: list[Amostra], resultados: list[Metricas]) -> str:
    linhas = [
        f"# Comparação systemone — {datetime.now(UTC):%Y-%m-%d %H:%M} UTC",
        "",
        f"Amostra: {len(amostras)} documentos reais, categoria mapeada para "
        f"{len(CATEGORIA_CANDIDATAS)} buckets candidatos. Ground truth = "
        "concordância com o que o lfm2:24b já decidiu no banco, não "
        "verdade absoluta (ver docs/VOCABULARIO_CANDIDATO_2026-10-07.md §1).",
        "",
        "| modelo | acurácia categoria | precisão tags | cobertura tags | "
        "latência categoria (mediana) | latência tags (mediana) | falhas |",
        "|---|---|---|---|---|---|---|",
    ]
    for m in resultados:
        lat_cat = (
            statistics.median(m.categoria_latencias) if m.categoria_latencias else 0.0
        )
        lat_tags = statistics.median(m.tags_latencias) if m.tags_latencias else 0.0
        linhas.append(
            f"| {m.modelo} | {m.categoria_acuracia:.0%} | {m.tags_precisao:.0%} | "
            f"{m.tags_cobertura:.0%} | {lat_cat:.2f}s | {lat_tags:.2f}s | {m.falhas} |"
        )
    return "\n".join(linhas) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sample", type=int, default=60)
    ap.add_argument("--models", type=str, default=",".join(MODELOS))
    ap.add_argument(
        "--out",
        type=Path,
        default=Path("docs") / f"COMPARACAO_SYSTEMONE_{datetime.now(UTC):%Y-%m-%d}.md",
    )
    ap.add_argument(
        "--raw-out",
        type=Path,
        default=Path("output") / f"systemone-raw-{datetime.now(UTC):%Y-%m-%d}.json",
    )
    args = ap.parse_args()
    modelos = [m.strip() for m in args.models.split(",") if m.strip()]

    amostras = coletar_amostras(args.sample)
    print(f"{len(amostras)} amostras coletadas")

    resultados: list[Metricas] = []
    todos_brutos: list[RegistroBruto] = []
    for modelo in modelos:
        print(f"--- {modelo} ---")
        m = Metricas(modelo=modelo)
        todos_brutos.extend(avaliar(amostras, modelo, m))
        print(
            f"categoria: {m.categoria_acuracia:.0%} ({m.categoria_acertos}/"
            f"{m.categoria_total}) | tags precisão={m.tags_precisao:.0%} "
            f"cobertura={m.tags_cobertura:.0%} | falhas={m.falhas}"
        )
        resultados.append(m)

    relatorio = formatar_relatorio(amostras, resultados)
    args.out.write_text(relatorio)
    print(f"\nrelatório salvo em {args.out}")

    args.raw_out.parent.mkdir(parents=True, exist_ok=True)
    conteudo_bruto = json.dumps([asdict(b) for b in todos_brutos], ensure_ascii=False)
    args.raw_out.write_text(conteudo_bruto)
    print(f"respostas brutas salvas em {args.raw_out}")


if __name__ == "__main__":
    main()
