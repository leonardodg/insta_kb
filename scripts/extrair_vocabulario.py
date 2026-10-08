#!/usr/bin/env python3
"""Extrai a frequência real de categoria/tags do banco, para alimentar o
vocabulário candidato do classificador de decisão (systemone).

Task 4 de docs/ai-plans/2026-10-07-classificador-decisao-systemone.md.

`categoria` hoje não é coluna própria -- vira tag `categoria:<nome>`
(ver core/knowledge/ingest.py:105-107). Este script separa os três grupos
que convivem em `documents.tags`: `categoria:*`, `colecao:*` (nome da
coleção do Instagram, fora de escopo aqui) e tag solta.

Normaliza por NFKD-fold (mesma lógica de client.coerce_categoria.norm) só
para juntar variação de acento/caixa ("saude"/"saúde"/"Saúde") -- NÃO funde
sinônimo semântico ("tech"/"tecnologia"): isso fica para revisão humana,
porque é julgamento de produto, não normalização de texto.

`tipo` não entra: describe_image() gera o campo (client.py:783) mas nenhum
call site persiste -- não há frequência real para minerar.

Uso: `uv run python scripts/extrair_vocabulario.py`
"""

from __future__ import annotations

import sys
import unicodedata
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import text  # noqa: E402

from infra.db import get_session  # noqa: E402

TOP_N = 40


def norm(s: str) -> str:
    """Casefold + remove acento, só para contar a mesma palavra uma vez."""
    decomposed = unicodedata.normalize("NFKD", s.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c)).strip()


def main() -> None:
    session = get_session()
    try:
        linhas = (
            session.execute(
                text(
                    "select jsonb_array_elements_text(tags::jsonb) as tag "
                    "from documents where tags is not null"
                )
            )
            .scalars()
            .all()
        )
    finally:
        session.close()

    categorias: Counter[str] = Counter()
    tags: Counter[str] = Counter()
    for bruta in linhas:
        if bruta.lower().startswith("categoria:"):
            categorias[norm(bruta[len("categoria:") :])] += 1
        elif bruta.lower().startswith("colecao:"):
            continue  # fora de escopo: nome de coleção do Instagram, não assunto
        else:
            tags[norm(bruta)] += 1

    print(f"=== categoria (normalizada, {len(categorias)} valores distintos) ===")
    for nome, n in categorias.most_common(TOP_N):
        print(f"{n:>6}  {nome}")

    print(f"\n=== tags livres (normalizada, top {TOP_N} de {len(tags)} distintas) ===")
    for nome, n in tags.most_common(TOP_N):
        print(f"{n:>6}  {nome}")


if __name__ == "__main__":
    main()
