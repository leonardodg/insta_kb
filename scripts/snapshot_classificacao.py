#!/usr/bin/env python3
"""Fotografia do que a IA generativa (`lfm2:24b`) já decidiu para
categoria/tags, ANTES de qualquer migração para o classificador de decisão
(systemone). Sem isso, não dá pra comparar "antes x depois" uma vez que a
task 6 (docs/ai-plans/2026-10-07-classificador-decisao-systemone.md) trocar
quem decide -- o valor em `documents.tags` é sobrescrito a cada reprocesso.

`tipo` fica de fora: não é persistido em lugar nenhum hoje (ver
docs/VOCABULARIO_CANDIDATO_2026-10-07.md §4), não há o que fotografar.

Saída: JSONL em output/ (gitignored -- é dado, não código), uma linha por
documento, com o `tags` cru (categoria:*/colecao:*/tag livre, do jeito que
está salvo).

Uso: `uv run python scripts/snapshot_classificacao.py`
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import text  # noqa: E402

from infra.db import get_session  # noqa: E402

CAMPOS = "id, source_url, ig_pk, title, tags, llm_provider, llm_model, created_at"


def exportar(destino: Path) -> int:
    session = get_session()
    try:
        linhas = session.execute(
            text(f"select {CAMPOS} from documents order by id")
        ).all()
    finally:
        session.close()

    destino.parent.mkdir(parents=True, exist_ok=True)
    with destino.open("w") as f:
        for linha in linhas:
            registro = {
                "id": linha.id,
                "source_url": linha.source_url,
                "ig_pk": linha.ig_pk,
                "title": linha.title,
                "tags": linha.tags,
                "llm_provider": linha.llm_provider,
                "llm_model": linha.llm_model,
                "created_at": (
                    linha.created_at.isoformat() if linha.created_at else None
                ),
            }
            f.write(json.dumps(registro, ensure_ascii=False) + "\n")
    return len(linhas)


def main() -> None:
    nome = f"snapshot-classificacao-ia-{datetime.now(UTC):%Y-%m-%d}.jsonl"
    destino = Path("output") / nome
    n = exportar(destino)
    print(f"{n} documentos salvos em {destino}")


if __name__ == "__main__":
    main()
