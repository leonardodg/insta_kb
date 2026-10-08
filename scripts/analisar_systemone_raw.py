#!/usr/bin/env python3
"""Análise offline do JSON bruto que `avaliar_systemone.py --raw-out`
produz -- sem rede, sem GPU. Varre threshold de `noul` pra tags e lista os
pares (esperada, prevista) de categoria que erraram, pra separar "ruído do
ground truth" de "modelo errando mesmo" (ver docs/VOCABULARIO_CANDIDATO_
2026-10-07.md §1 sobre o ground truth não ser verdade absoluta).

Item 1/3 do plano de continuação (bright-nibbling-ocean.md).

Uso: `uv run python scripts/analisar_systemone_raw.py output/systemone-raw-<data>.json`
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

THRESHOLDS = (0.3, 0.5, 0.7, 0.8, 0.9)


def carregar(caminho: Path) -> list[dict[str, Any]]:
    return json.loads(caminho.read_text())


def por_modelo(registros: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    agrupado: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in registros:
        agrupado[r["modelo"]].append(r)
    return agrupado


def varrer_thresholds_tags(registros: list[dict[str, Any]]) -> str:
    linhas = ["| threshold | precisão | cobertura | f1 |", "|---|---|---|---|"]
    for limiar in THRESHOLDS:
        vp = fp = fn = 0
        for r in registros:
            esperadas = set(r["tags_esperadas"])
            preditas = {tag for tag, p in r["tags_noul"].items() if p > limiar}
            vp += len(preditas & esperadas)
            fp += len(preditas - esperadas)
            fn += len(esperadas - preditas)
        precisao = vp / (vp + fp) if (vp + fp) else 0.0
        cobertura = vp / (vp + fn) if (vp + fn) else 0.0
        f1 = (
            2 * precisao * cobertura / (precisao + cobertura)
            if (precisao + cobertura)
            else 0.0
        )
        linhas.append(f"| {limiar} | {precisao:.0%} | {cobertura:.0%} | {f1:.0%} |")
    return "\n".join(linhas)


def confusao_categoria(registros: list[dict[str, Any]], top: int = 15) -> str:
    pares: Counter[tuple[str, str]] = Counter()
    exemplos: dict[tuple[str, str], list[int]] = defaultdict(list)
    for r in registros:
        esperada, prevista = r["categoria_esperada"], r["categoria_prevista"]
        if prevista is None or prevista == esperada:
            continue
        par = (esperada, prevista)
        pares[par] += 1
        exemplos[par].append(r["doc_id"])

    linhas = ["| esperada | prevista | n | exemplos (doc_id) |", "|---|---|---|---|"]
    for (esperada, prevista), n in pares.most_common(top):
        docs = ", ".join(str(d) for d in exemplos[(esperada, prevista)][:5])
        linhas.append(f"| {esperada} | {prevista} | {n} | {docs} |")
    return "\n".join(linhas)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("raw_in", type=Path)
    args = ap.parse_args()

    registros = carregar(args.raw_in)
    agrupado = por_modelo(registros)

    for modelo, regs in agrupado.items():
        print(f"\n=== {modelo} ({len(regs)} amostras) ===")
        print("\n-- threshold de tags (noul) --")
        print(varrer_thresholds_tags(regs))
        print("\n-- confusão de categoria (esperada x prevista, só erros) --")
        print(confusao_categoria(regs))


if __name__ == "__main__":
    main()
