"""Classificação por LLM (CLASSIFIER_PROVIDER=llm): vocabulário fechado,
nunca levanta, e o caminho systemone continua sendo o padrão."""

from __future__ import annotations

from typing import Any

import pytest

from core.knowledge import ingest

MAX_TAGS = ingest.MAX_TAGS_LLM


def test_prompt_lista_o_vocabulario_e_corta_o_texto() -> None:
    prompt = ingest.build_classify_prompt("x" * (ingest.ESTADO_MAX_CHARS + 500))
    for valor in ("receitas", "tutorial", "vegano"):
        assert valor in prompt
    assert "x" * (ingest.ESTADO_MAX_CHARS + 1) not in prompt


def test_valores_fora_do_vocabulario_sao_descartados(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake(prompt: str) -> dict[str, Any]:
        return {
            "categoria": "Receitas",
            "tipo": "inventado",
            "tags": ["VEGANO", "bolo", "nao-existe", "bolo", *["doces"] * 3],
        }

    monkeypatch.setattr(ingest.llm, "generate_json", fake)
    out = ingest._classificar_llm("texto")  # pyright: ignore[reportPrivateUsage]
    assert out["categoria"] == "receitas"
    assert out["tipo"] == "outros"
    assert out["tags"] == ["vegano", "bolo", "doces"]


def test_tags_limitadas(monkeypatch: pytest.MonkeyPatch) -> None:
    def todas(prompt: str) -> dict[str, Any]:
        return {"tags": list(ingest.TAGS_CANDIDATAS)}

    monkeypatch.setattr(ingest.llm, "generate_json", todas)
    out = ingest._classificar_llm("t")  # pyright: ignore[reportPrivateUsage]
    assert len(out["tags"]) == MAX_TAGS


def test_falha_do_llm_vira_sem_classificacao(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(prompt: str) -> dict[str, Any]:
        raise RuntimeError("quota")

    monkeypatch.setattr(ingest.llm, "generate_json", boom)
    out = ingest._classificar_llm("t")  # pyright: ignore[reportPrivateUsage]
    assert out == {"categoria": None, "tipo": None, "tags": []}


def test_provider_escolhe_o_caminho(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []

    def via(name: str) -> Any:
        def fn(texto: str) -> dict[str, Any]:
            called.append(name)
            return {}

        return fn

    monkeypatch.setattr(ingest, "_classificar_llm", via("llm"))
    monkeypatch.setattr(ingest, "_classificar_systemone", via("s1"))
    monkeypatch.setattr(ingest.settings, "CLASSIFIER_PROVIDER", "llm")
    ingest._classificar("t")  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(ingest.settings, "CLASSIFIER_PROVIDER", "systemone")
    ingest._classificar("t")  # pyright: ignore[reportPrivateUsage]
    assert called == ["llm", "s1"]
