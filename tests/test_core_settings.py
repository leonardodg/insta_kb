"""Settings do perfil público do MCP e do provider Workers AI."""

from __future__ import annotations

import hashlib

import pytest

from core.settings.config import Settings, parse_token_hashes, workers_ai_config_errors

H1 = hashlib.sha256(b"token-um").hexdigest()
H2 = hashlib.sha256(b"token-dois").hexdigest()


def _settings(**overrides: object) -> Settings:
    # _env_file=None: o teste não pode depender do .env real da máquina.
    return Settings(PROJECT_ROOT="/app", _env_file=None, **overrides)  # type: ignore[call-arg]


def test_defaults_locais_preservados() -> None:
    cfg = _settings()
    assert cfg.MCP_PROFILE == "full"
    assert cfg.EMBEDDING_PROVIDER == "ollama"
    assert cfg.MCP_AUTH_TOKEN_SHA256 == ""


def test_parse_token_hashes_aceita_lista_para_rotacao() -> None:
    assert parse_token_hashes(f"{H1}, {H2}") == (H1, H2)


def test_parse_token_hashes_vazio() -> None:
    assert parse_token_hashes("") == ()
    assert parse_token_hashes(" , ") == ()


@pytest.mark.parametrize(
    "raw",
    [
        "token-em-claro-colado-por-engano",
        H1.upper(),
        H1[:-1],
        H1 + "0",
        f"{H1},nao-hex",
    ],
)
def test_parse_token_hashes_rejeita_entrada_invalida_sem_ecoar(raw: str) -> None:
    with pytest.raises(ValueError) as exc:
        parse_token_hashes(raw)
    # Nunca ecoa o valor: pode ser um token colado no lugar do hash.
    for piece in raw.split(","):
        assert piece.strip() not in str(exc.value)


def test_workers_ai_sem_credenciais_lista_so_nomes() -> None:
    cfg = _settings(EMBEDDING_PROVIDER="workers_ai")
    assert workers_ai_config_errors(cfg) == [
        "WORKERS_AI_ACCOUNT_ID",
        "WORKERS_AI_API_TOKEN",
    ]


def test_workers_ai_com_credenciais_ok() -> None:
    cfg = _settings(
        EMBEDDING_PROVIDER="workers_ai",
        WORKERS_AI_ACCOUNT_ID="conta-fake",
        WORKERS_AI_API_TOKEN="token-fake",
    )
    assert workers_ai_config_errors(cfg) == []


def test_ollama_nao_exige_credenciais_workers_ai() -> None:
    assert workers_ai_config_errors(_settings()) == []
