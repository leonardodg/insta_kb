"""Unit tests for infra.llm.systemone. No real Ollama server required: HTTP
calls are mocked via monkeypatching httpx.post, same style as
test_infra_llm_client.py."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from infra.llm import systemone


def _fake_response(json_body: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(raise_for_status=lambda: None, json=lambda: json_body)


def test_systemone_decide_happy_path(monkeypatch: pytest.MonkeyPatch):
    captured: dict[str, Any] = {}

    def fake_post(url: str, json: dict[str, Any], timeout: float) -> SimpleNamespace:
        captured["url"] = url
        captured["json"] = json
        return _fake_response(
            {
                "model": "tev1:0.8b",
                "answers": {
                    "categoria": {
                        "type": "choice",
                        "choice": "receita",
                        "probabilities": {"receita": 0.9, "outros": 0.1},
                        "confidence": 0.8,
                    }
                },
            }
        )

    monkeypatch.setattr(systemone.httpx, "post", fake_post)
    pergunta_categoria = systemone.build_categoria_question(["receita", "outros"])
    resultado = systemone.systemone_decide(
        state={"body": "bolo de cenoura"},
        questions={"categoria": pergunta_categoria},
        model="tev1:0.8b",
    )

    assert resultado["ok"] is True
    assert resultado["answers"]["categoria"]["choice"] == "receita"
    assert "/v1/systemone" in captured["url"]
    assert captured["json"]["model"] == "tev1:0.8b"
    assert captured["json"]["state"] == {"body": "bolo de cenoura"}


def test_systemone_decide_sends_keep_alive_when_set(monkeypatch: pytest.MonkeyPatch):
    # keep_alive=0 é o que evita o modelo (~10GB) sobreviver na VRAM entre
    # chamadas e derrubar o próximo Whisper por OOM (incidente real,
    # 2026-10-08) -- confere que ele chega mesmo no payload HTTP.
    captured: dict[str, Any] = {}

    def fake_post(url: str, json: dict[str, Any], timeout: float) -> SimpleNamespace:
        captured["json"] = json
        return _fake_response({"answers": {}})

    monkeypatch.setattr(systemone.httpx, "post", fake_post)
    systemone.systemone_decide(
        state={},
        questions={},
        model="nimble:9b",
        options=systemone.SystemOneCallOptions(keep_alive=0),
    )
    assert captured["json"]["keep_alive"] == 0


def test_systemone_decide_omits_keep_alive_when_not_set(
    monkeypatch: pytest.MonkeyPatch,
):
    captured: dict[str, Any] = {}

    def fake_post(url: str, json: dict[str, Any], timeout: float) -> SimpleNamespace:
        captured["json"] = json
        return _fake_response({"answers": {}})

    monkeypatch.setattr(systemone.httpx, "post", fake_post)
    systemone.systemone_decide(state={}, questions={}, model="nimble:9b")
    assert "keep_alive" not in captured["json"]


def test_systemone_decide_network_error_becomes_ok_false(
    monkeypatch: pytest.MonkeyPatch,
):
    def fake_post(url: str, json: dict[str, Any], timeout: float) -> SimpleNamespace:
        raise ConnectionError("recusado")

    monkeypatch.setattr(systemone.httpx, "post", fake_post)
    resultado = systemone.systemone_decide(state={}, questions={}, model="tev1:0.8b")

    assert resultado["ok"] is False
    assert "recusado" in resultado["error"]


def test_systemone_decide_missing_answers_key_becomes_ok_false(
    monkeypatch: pytest.MonkeyPatch,
):
    def fake_post(url: str, json: dict[str, Any], timeout: float) -> SimpleNamespace:
        return _fake_response({"model": "tev1:0.8b"})  # sem "answers"

    monkeypatch.setattr(systemone.httpx, "post", fake_post)
    resultado = systemone.systemone_decide(state={}, questions={}, model="tev1:0.8b")

    assert resultado["ok"] is False
    assert "answers" in resultado["error"]


def test_build_categoria_question_is_a_choice_over_the_given_vocabulary():
    pergunta = systemone.build_categoria_question(["receita", "viagem", "outros"])
    assert pergunta["type"] == "choice"
    assert pergunta.get("criteria") == {
        "receita": "receita",
        "viagem": "viagem",
        "outros": "outros",
    }


def test_build_tipo_question_is_a_choice_over_the_given_vocabulary():
    pergunta = systemone.build_tipo_question(["receita", "meme"])
    assert pergunta["type"] == "choice"
    assert set(pergunta.get("criteria") or []) == {"receita", "meme"}


def test_build_tags_questions_makes_one_noul_per_candidate_with_reverse_map():
    candidatas = ["viagem", "bitcoin"]
    perguntas, chave_para_tag = systemone.build_tags_questions(candidatas)

    assert len(perguntas) == len(candidatas)
    assert all(p["type"] == "noul" for p in perguntas.values())
    # a chave->tag tem que devolver exatamente as candidatas, na ordem
    assert list(chave_para_tag.values()) == ["viagem", "bitcoin"]
    # cada chave do dict de perguntas tem entrada correspondente no reverse map
    assert set(perguntas) == set(chave_para_tag)


def test_build_tags_questions_raises_over_the_max_candidates():
    excesso = systemone.MAX_QUESTIONS_PER_CALL + 1
    candidatas = [f"tag{i}" for i in range(excesso)]
    with pytest.raises(ValueError, match=str(excesso)):
        systemone.build_tags_questions(candidatas)


def test_build_tags_questions_accepts_exactly_the_max_candidates():
    candidatas = [f"tag{i}" for i in range(systemone.MAX_QUESTIONS_PER_CALL)]
    perguntas, _ = systemone.build_tags_questions(candidatas)
    assert len(perguntas) == len(candidatas)


def test_parse_choice_returns_the_choice_value():
    answers = {"categoria": {"type": "choice", "choice": "receita"}}
    assert systemone.parse_choice(answers, "categoria") == "receita"


def test_parse_choice_returns_none_when_key_missing():
    assert systemone.parse_choice({}, "categoria") is None


def test_parse_choice_returns_none_when_answer_is_not_a_choice():
    answers = {"categoria": {"type": "noul", "noul": 0.9}}
    assert systemone.parse_choice(answers, "categoria") is None


def test_parse_tags_filters_by_threshold_and_preserves_candidate_order():
    _, chave_para_tag = systemone.build_tags_questions(["viagem", "bitcoin", "dog"])
    answers = {
        "tag_0": {"type": "noul", "noul": 0.9},  # viagem: entra
        "tag_1": {"type": "noul", "noul": 0.2},  # bitcoin: fora
        "tag_2": {"type": "noul", "noul": 0.51},  # dog: entra, raspando
    }
    assert systemone.parse_tags(answers, chave_para_tag) == ["viagem", "dog"]


def test_parse_tags_missing_answer_counts_as_not_selected():
    _, chave_para_tag = systemone.build_tags_questions(["viagem"])
    assert systemone.parse_tags({}, chave_para_tag) == []
