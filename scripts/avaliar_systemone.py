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
import statistics
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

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
    "energia": "financas",
    "ciencias": "ciencias",
    "estudo": "ciencias",
}

TAGS_CANDIDATAS = [
    "receitas",
    "saude",
    "cozinha",
    "healthy",
    "ingles",
    "tecnologia",
    "dicas",
    "tutorial",
    "culinaria",
    "cooking",
    "tech",
    "dieta",
    "ia",
    "saudavel",
    "linguagem",
    "doces",
    "aprendizagem",
    "foodie",
    "aprendizado",
    "seguranca",
    "vegan",
    "bolo",
    "desenvolvimento",
    "educacao",
    "economia",
    "idiomas",
    "food",
    "ai",
    "nutricao",
    "vegano",
]

MODELOS = ["tev1:4b", "nimble:9b"]
ESTADO_MAX_CHARS = 800  # material é só contexto pra decisão, não precisa do doc inteiro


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
            norm(t) for t in tags_brutas if not t.lower().startswith(prefixos_fora)
        }
        amostras.append(
            Amostra(
                doc_id=doc_id,
                estado={"conteudo": texto[:ESTADO_MAX_CHARS]},
                categoria_esperada=bucket,
                tags_esperadas=tags_livres & set(TAGS_CANDIDATAS),
            )
        )
    return amostras


def avaliar_categoria(amostras: list[Amostra], modelo: str, m: Metricas) -> None:
    pergunta = systemone.build_categoria_question(CATEGORIA_CANDIDATAS)
    for amostra in amostras:
        inicio = time.monotonic()
        resultado = systemone.systemone_decide(
            state=amostra.estado, questions={"categoria": pergunta}, model=modelo
        )
        m.categoria_latencias.append(time.monotonic() - inicio)
        if not resultado["ok"]:
            m.falhas += 1
            continue
        escolha = systemone.parse_choice(resultado["answers"], "categoria")
        m.categoria_total += 1
        if escolha == amostra.categoria_esperada:
            m.categoria_acertos += 1


def avaliar_tags(amostras: list[Amostra], modelo: str, m: Metricas) -> None:
    perguntas, chave_para_tag = systemone.build_tags_questions(TAGS_CANDIDATAS)
    for amostra in amostras:
        inicio = time.monotonic()
        resultado = systemone.systemone_decide(
            state=amostra.estado, questions=perguntas, model=modelo
        )
        m.tags_latencias.append(time.monotonic() - inicio)
        if not resultado["ok"]:
            m.falhas += 1
            continue
        preditas = set(systemone.parse_tags(resultado["answers"], chave_para_tag))
        m.tags_vp += len(preditas & amostra.tags_esperadas)
        m.tags_fp += len(preditas - amostra.tags_esperadas)
        m.tags_fn += len(amostra.tags_esperadas - preditas)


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
    args = ap.parse_args()
    modelos = [m.strip() for m in args.models.split(",") if m.strip()]

    amostras = coletar_amostras(args.sample)
    print(f"{len(amostras)} amostras coletadas")

    resultados: list[Metricas] = []
    for modelo in modelos:
        print(f"--- {modelo} ---")
        m = Metricas(modelo=modelo)
        avaliar_categoria(amostras, modelo, m)
        avaliar_tags(amostras, modelo, m)
        print(
            f"categoria: {m.categoria_acuracia:.0%} ({m.categoria_acertos}/"
            f"{m.categoria_total}) | tags precisão={m.tags_precisao:.0%} "
            f"cobertura={m.tags_cobertura:.0%} | falhas={m.falhas}"
        )
        resultados.append(m)

    relatorio = formatar_relatorio(amostras, resultados)
    args.out.write_text(relatorio)
    print(f"\nrelatório salvo em {args.out}")


if __name__ == "__main__":
    main()
