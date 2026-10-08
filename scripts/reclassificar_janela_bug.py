#!/usr/bin/env python3
"""Reclassifica os documentos que caíram na janela de bugs da entrega do
systemone (2026-10-08, ~11:08-11:19 UTC): `SYSTEMONE_URL` duplicada e o
container `ollama` em 0.32.9 (sem `/v1/systemone`) faziam `_classificar`
falhar em silêncio -- os documentos foram salvos sem categoria/tipo/tags.
Corrigido em commits `4faab06`/`e068197`; este script é a reparação
pontual dos que já tinham sido gravados antes do fix.

Não é um script de uso recorrente -- roda uma vez, nos ids conhecidos.

Uso: `uv run python scripts/reclassificar_janela_bug.py`
"""

from __future__ import annotations

import json

from sqlalchemy import text

# PLC2701 (acesso a membro privado): `_classificar` é interno de
# ingest.py de propósito (não é API pública) -- mas é exatamente a lógica
# que precisa rodar de novo nos 6 docs afetados, idêntica à de produção.
# Expor uma versão pública só pra este script único seria API nova pra um
# uso que não se repete (mesmo raciocínio de `ig_worker._default_transcribe`
# em ig_reprocessar.py, já aceito no projeto).
from core.knowledge.ingest import (
    _classificar,  # noqa: PLC2701  # pyright: ignore[reportPrivateUsage]
)
from infra.db import get_session

IDS = [3901, 3902, 3903, 3904, 3905, 3906]


def main() -> None:
    session = get_session()
    try:
        for doc_id in IDS:
            row = session.execute(
                text("select tags, transcription_text from documents where id = :id"),
                {"id": doc_id},
            ).one_or_none()
            if row is None:
                print(f"{doc_id}: não encontrado, pulando")
                continue
            tags_atuais: list[str] = row.tags or []
            classificacao = _classificar(row.transcription_text or "")

            novas_tags = list(classificacao["tags"])
            categoria = (classificacao["categoria"] or "").strip()
            if categoria and categoria.lower() != "outros":
                novas_tags.append(f"categoria:{categoria}")
            tipo = (classificacao["tipo"] or "").strip()
            if tipo and tipo.lower() != "outros":
                novas_tags.append(f"tipo:{tipo}")

            tags_final = list(dict.fromkeys([*novas_tags, *tags_atuais]))
            session.execute(
                text("update documents set tags = :tags where id = :id"),
                {"tags": json.dumps(tags_final), "id": doc_id},
            )
            session.commit()
            print(f"{doc_id}: {tags_atuais} -> {tags_final}")
    finally:
        session.close()


if __name__ == "__main__":
    main()
