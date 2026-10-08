#!/usr/bin/env python3
"""Simula fundir sinônimos nas TAGS_CANDIDATAS, reaproveitando o JSON bruto
já coletado -- sem rede, sem GPU. Prova (ou refuta) a hipótese de que a
precisão baixa de tags é vocabulário redundante, não o modelo errando, antes
de gastar outra rodada de GPU reformulando as perguntas de verdade.

Regra de fusão: previsto = "sim" se o MAIOR noul do grupo passar do
threshold; esperado = "sim" se QUALQUER tag do grupo estiver no ground
truth. É uma aproximação (o modelo real, perguntado só pelo rótulo
fundido, pode responder diferente) -- documentado, não escondido.

Uso: `uv run python scripts/simular_fusao_tags.py output/systemone-raw-<data>.json`
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

THRESHOLDS = (0.3, 0.5, 0.7, 0.8, 0.9)

# Grupos de sinônimo observados nos falsos positivos (ver análise qualitativa
# -- doc 3898: tech/tecnologia/aprendizado/aprendizagem/educacao/dicas/tutorial
# todos relacionados ao mesmo conteúdo) + os já flagados em
# docs/VOCABULARIO_CANDIDATO_2026-10-07.md §3 (ingles/idiomas, ia/ai,
# vegan/vegano, saude/saudavel).
GRUPOS = {
    "tecnologia": {"tech", "tecnologia"},
    "idiomas": {"ingles", "idiomas"},
    "ia": {"ia", "ai"},
    "vegano": {"vegan", "vegano"},
    "saude": {"saude", "saudavel"},
    "comida": {"cozinha", "culinaria", "cooking", "food", "foodie"},
    "aprendizagem": {"aprendizado", "aprendizagem", "educacao"},
}

# tag solta -> rótulo fundido (ou ela mesma, se não faz parte de grupo)
TAG_PARA_ROTULO: dict[str, str] = {}
for rotulo, membros in GRUPOS.items():
    for tag in membros:
        TAG_PARA_ROTULO[tag] = rotulo


def fundir_tag(tag: str) -> str:
    return TAG_PARA_ROTULO.get(tag, tag)


def avaliar_fundido(
    registros: list[dict[str, Any]], limiar: float
) -> tuple[float, float]:
    vp = fp = fn = 0
    for r in registros:
        esperadas_fundidas = {fundir_tag(t) for t in r["tags_esperadas"]}
        por_rotulo: dict[str, float] = defaultdict(float)
        for tag, p in r["tags_noul"].items():
            rotulo = fundir_tag(tag)
            por_rotulo[rotulo] = max(por_rotulo[rotulo], p)
        preditas_fundidas = {rotulo for rotulo, p in por_rotulo.items() if p > limiar}
        vp += len(preditas_fundidas & esperadas_fundidas)
        fp += len(preditas_fundidas - esperadas_fundidas)
        fn += len(esperadas_fundidas - preditas_fundidas)
    precisao = vp / (vp + fp) if (vp + fp) else 0.0
    cobertura = vp / (vp + fn) if (vp + fn) else 0.0
    return precisao, cobertura


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("raw_in", type=Path)
    args = ap.parse_args()
    registros = json.loads(args.raw_in.read_text())

    n_original = len({t for r in registros for t in r["tags_noul"]})
    n_rotulos = n_original - sum(len(m) - 1 for m in GRUPOS.values())
    print(f"vocabulário: {n_original} candidatas -> {n_rotulos} rótulos fundidos")

    por_modelo: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in registros:
        por_modelo[r["modelo"]].append(r)

    for modelo, regs in por_modelo.items():
        print(f"\n=== {modelo} ({len(regs)} amostras) -- com fusão ===")
        print("| threshold | precisão | cobertura | f1 |")
        print("|---|---|---|---|")
        for limiar in THRESHOLDS:
            precisao, cobertura = avaliar_fundido(regs, limiar)
            f1 = (
                2 * precisao * cobertura / (precisao + cobertura)
                if (precisao + cobertura)
                else 0.0
            )
            print(f"| {limiar} | {precisao:.0%} | {cobertura:.0%} | {f1:.0%} |")


if __name__ == "__main__":
    main()
