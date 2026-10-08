"""Cliente do Ollama `/v1/systemone`: modelos de decisão (Laya, Tev1,
Nimble) que pontuam `choice`/`noul`/`score` num único forward pass, sem
texto livre.

Módulo separado de `infra.llm.client`, não uma entrada a mais em
`client.PROVIDERS`: o contrato de `PROVIDERS` é `str in, str out`
(chat/generate); aqui é `state + questions -> answers tipadas com
probabilidade`. Ver docs/ai-plans/2026-10-07-classificador-decisao-
systemone.md (seção Decisões) no projeto que motivou este módulo.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal, NotRequired, TypedDict, cast

import httpx

from core.settings.config import settings

logger = logging.getLogger(__name__)

# Mesmo servidor de infra.llm.client (OLLAMA_URL) -- /v1/systemone é só
# outro endpoint do mesmo Ollama, não um serviço à parte. Ver nota em
# core/settings/config.py sobre por que isto não é uma setting própria.
SYSTEMONE_URL = settings.OLLAMA_URL
SYSTEMONE_TIMEOUT = settings.SYSTEMONE_TIMEOUT

# Teto do endpoint: até 64 perguntas por chamada. Quem tiver mais candidatas
# (ex.: vocabulário de tags grande) pagina em mais de uma chamada -- decisão
# do chamador, não algo para este módulo truncar em silêncio.
MAX_QUESTIONS_PER_CALL = 64


class SystemOneQuestion(TypedDict):
    """Uma pergunta do payload `/v1/systemone`. `type`/`instructions` são
    sempre obrigatórios; `criteria` só existe em "choice"/"score" -- "noul"
    não tem (por isso `NotRequired`, não um `total=False` geral, que deixaria
    `type`/`instructions` também opcionais sem motivo).

    `type`: "choice" (uma entre `criteria`, dict rótulo->descrição), "noul"
    (sim/não, sem `criteria`) ou "score" (`criteria` é a lista de rótulos da
    escala, do mais baixo ao mais alto).
    """

    type: Literal["choice", "noul", "score"]
    instructions: str
    criteria: NotRequired[dict[str, str] | list[str]]


class SystemOneChoiceAnswer(TypedDict):
    """Resposta a uma pergunta `choice`."""

    type: Literal["choice"]
    choice: str
    probabilities: dict[str, float]
    confidence: float


class SystemOneNoulAnswer(TypedDict):
    """Resposta a uma pergunta `noul`: probabilidade de "sim", em [0, 1]."""

    type: Literal["noul"]
    noul: float


class SystemOneScoreAnswer(TypedDict):
    """Resposta a uma pergunta `score`."""

    type: Literal["score"]
    score: float
    legend: dict[str, str]
    probabilities: dict[str, float]
    confidence: float


@dataclass(frozen=True)
class SystemOneCallOptions:
    """As 3 opções de transporte de `systemone_decide`, raramente
    sobrescritas (nenhum chamador real usa `url`/`timeout` hoje) --
    agrupadas em vez de 3 kwargs soltos (mesmo padrão de `IngestMeta`/
    `ProcessDeps`/`CatalogFilters` em `core.contracts`).

    `keep_alive`: mesmo campo do resto da API do Ollama -- quanto tempo o
    modelo fica residente depois da chamada. Sem isso, um modelo de ~10GB
    (nimble:9b) sobrevive na VRAM entre chamadas e derruba o próximo
    `transcriber.AudioTranscriber`/Whisper por OOM, mesmo sem nenhum render
    do ComfyUI ativo -- incidente real medido em produção em 2026-10-08
    (ver docs/HANDOFF.md). `None` deixa o default do servidor valer.
    """

    url: str | None = None
    timeout: float | None = None
    keep_alive: str | int | None = None


def systemone_decide(
    state: dict[str, Any],
    questions: dict[str, SystemOneQuestion],
    model: str,
    *,
    options: SystemOneCallOptions | None = None,
) -> dict[str, Any]:
    """Chama `/v1/systemone`. Nunca levanta: erro de rede ou resposta fora
    do esquema vira `{"ok": False, "error": ...}`, igual ao resto de
    `infra/llm/client.py`.
    """
    options = options or SystemOneCallOptions()
    payload: dict[str, Any] = {"model": model, "state": state, "questions": questions}
    if options.keep_alive is not None:
        payload["keep_alive"] = options.keep_alive
    timeout = options.timeout if options.timeout is not None else SYSTEMONE_TIMEOUT
    try:
        resp = httpx.post(
            f"{(options.url or SYSTEMONE_URL)}/v1/systemone",
            json=payload,
            timeout=timeout,
        )
        resp.raise_for_status()
        body = resp.json()
    except Exception as exc:
        logger.warning("systemone (%s) falhou: %s", model, exc)
        return {"ok": False, "error": f"systemone call failed: {exc}"}

    answers = body.get("answers")
    if not isinstance(answers, dict):
        return {"ok": False, "error": "systemone response missing 'answers'"}
    return {"ok": True, "model": body.get("model", model), "answers": answers}


def build_categoria_question(categories: list[str]) -> SystemOneQuestion:
    """Pergunta `choice` para a categoria, mesmo vocabulário fechado que
    `client.coerce_categoria` já usa hoje."""
    return {
        "type": "choice",
        "instructions": (
            "A qual categoria este conteúdo pertence? Escolha pelo ASSUNTO do conteúdo."
        ),
        "criteria": {c: c for c in categories},
    }


def build_tipo_question(tipos: list[str]) -> SystemOneQuestion:
    """Pergunta `choice` para o tipo de conteúdo (receita, dica, meme...)."""
    return {
        "type": "choice",
        "instructions": "Qual é o tipo deste conteúdo?",
        "criteria": {t: t for t in tipos},
    }


def build_tags_questions(
    candidatas: list[str],
) -> tuple[dict[str, SystemOneQuestion], dict[str, str]]:
    """Uma pergunta `noul` por tag candidata.

    Tag é multi-rótulo -- `choice` só permite escolher uma -- então cada
    candidata vira uma pergunta sim/não independente. Devolve também o
    mapa chave->tag porque as chaves do payload precisam ser identificadores
    (a tag crua pode ter espaço/acento).

    Levanta `ValueError` acima de `MAX_QUESTIONS_PER_CALL`: é o teto do
    endpoint por chamada, e paginar é decisão do chamador.
    """
    if len(candidatas) > MAX_QUESTIONS_PER_CALL:
        raise ValueError(
            f"{len(candidatas)} tags candidatas excede o teto de "
            f"{MAX_QUESTIONS_PER_CALL} perguntas por chamada do systemone"
        )
    perguntas: dict[str, SystemOneQuestion] = {}
    chave_para_tag: dict[str, str] = {}
    for i, tag in enumerate(candidatas):
        chave = f"tag_{i}"
        chave_para_tag[chave] = tag
        perguntas[chave] = {
            "type": "noul",
            "instructions": f'O conteúdo menciona ou trata de "{tag}"?',
        }
    return perguntas, chave_para_tag


def parse_choice(answers: dict[str, Any], key: str) -> str | None:
    """Extrai o `choice` de uma resposta, ou `None` se ausente/mal-formada."""
    bruta = answers.get(key)
    if not isinstance(bruta, dict):
        return None
    resposta = cast("dict[str, Any]", bruta)
    if resposta.get("type") != "choice":
        return None
    choice = resposta.get("choice")
    return str(choice) if choice else None


def parse_tags(
    answers: dict[str, Any],
    chave_para_tag: dict[str, str],
    *,
    threshold: float = 0.5,
) -> list[str]:
    """As tags cujo `noul` passou do threshold, na ordem das candidatas.
    Chave ausente na resposta conta como não selecionada, não como erro."""
    selecionadas: list[str] = []
    for chave, tag in chave_para_tag.items():
        bruta = answers.get(chave)
        if not isinstance(bruta, dict):
            continue
        resposta = cast("dict[str, Any]", bruta)
        if float(resposta.get("noul", 0.0)) > threshold:
            selecionadas.append(tag)
    return selecionadas
