"""Unit tests for core.knowledge.knowledge. Postgres/Ollama are never touched:
db.get_session/save_document/search_documents and llm.generate_structured/
embed/chat are monkeypatched with fakes."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from core.knowledge import ingest, knowledge, query


class FakeSession:
    def __init__(self) -> None:
        self.closed = False
        self.rolled_back = False

    def close(self) -> None:
        self.closed = True

    def rollback(self) -> None:
        self.rolled_back = True


class FakeDoc:
    def __init__(self, **kw: Any) -> None:
        self.id = 1
        self.title = kw.get("title")
        self.summary = kw.get("summary")
        self.tutorial = kw.get("tutorial")
        self.tags = kw.get("tags")
        self.source_url = kw.get("source_url")
        self.platform = kw.get("platform")
        self.type = kw.get("type")
        self.transcription_text = kw.get("transcription_text")
        self.ig_pk = kw.get("ig_pk")
        self.llm_model = kw.get("llm_model")
        self.objectives = kw.get("objectives")
        self.created_at = kw.get("created_at", "2026-01-01")
        self.duration_seconds = kw.get("duration_seconds")


def test_ingest_text_empty_text_short_circuits():
    result = knowledge.ingest_text("   ")
    assert result == {"ok": False, "error": "empty text"}


def test_ingest_text_llm_failure_propagates(monkeypatch: pytest.MonkeyPatch):
    def _fail(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"ok": False, "error": "boom"}

    monkeypatch.setattr(knowledge.llm, "generate_structured", _fail)
    result = knowledge.ingest_text("algum conteúdo")
    assert result == {"ok": False, "stage": "llm", "error": "boom"}


def _fake_systemone_decide(
    state: Any, questions: dict[str, Any], model: str, **_kwargs: Any
) -> dict[str, Any]:
    """Responde qualquer pergunta `choice`/`noul` de forma determinística:
    `choice` escolhe "outros" se existir na lista, senão a primeira
    opção; `noul` sempre "não". Suficiente para testar o encanamento
    (ingest -> _classificar -> systemone_decide -> tags/categoria/tipo)
    sem bater na rede."""
    answers: dict[str, Any] = {}
    for key, pergunta in questions.items():
        if pergunta["type"] == "choice":
            criterios = list(pergunta.get("criteria") or {})
            escolha = "outros" if "outros" in criterios else next(iter(criterios), None)
            answers[key] = {"type": "choice", "choice": escolha, "probabilities": {}}
        elif pergunta["type"] == "noul":
            answers[key] = {"type": "noul", "noul": 0.0}
    return {"ok": True, "model": model, "answers": answers}


def test_ingest_text_happy_path(monkeypatch: pytest.MonkeyPatch):
    def _generate(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "resumo": "um resumo",
            "tutorial": "um tutorial",
            "objetivos": ["a"],
            "provider": "ollama",
            "model": "lfm2:24b",
        }

    monkeypatch.setattr(knowledge.llm, "generate_structured", _generate)
    monkeypatch.setattr(knowledge.systemone, "systemone_decide", _fake_systemone_decide)

    def _embed(_text: str, **_k: Any) -> list[float]:
        return [0.1, 0.2]

    monkeypatch.setattr(knowledge.llm, "embed", _embed)
    monkeypatch.setattr(knowledge.llm, "EMBEDDING_MODEL", "mxbai-embed-large")

    session = FakeSession()
    monkeypatch.setattr(knowledge.db, "get_session", lambda: session)

    saved_kwargs: dict[str, Any] = {}

    def fake_save_document(sess: Any, draft: Any, **kwargs: Any) -> FakeDoc:
        saved_kwargs.update(draft)
        return FakeDoc(
            title=draft["title"],
            summary=draft["summary"],
            tutorial=draft["tutorial"],
            tags=draft["tags"],
            source_url=draft["source_url"],
            platform=draft["platform"],
            type=draft["type"],
            transcription_text=draft["transcription_text"],
        )

    monkeypatch.setattr(knowledge.db, "save_document", fake_save_document)

    def _write_markdown_copy(doc: Any, path: Any) -> dict[str, Any]:
        return {"ok": True, "skipped": True}

    monkeypatch.setattr(knowledge.vault, "write_markdown_copy", _write_markdown_copy)

    result = knowledge.ingest_text(
        "conteúdo de teste", meta={"extra_tags": ["colecao:Dev"]}
    )
    assert result["ok"] is True
    assert result["document_id"] == 1
    assert "colecao:Dev" in result["tags"]
    # tipo "outros" não vira tag (mesma regra de categoria "outros")
    assert not any(t.startswith("tipo:") for t in result["tags"])
    assert session.closed is True
    assert saved_kwargs["summary"] == "um resumo"


def _ingest_text_happy_deps(monkeypatch: pytest.MonkeyPatch) -> FakeSession:
    """Monkeypatches comuns a ingest_text (LLM/systemone/embed/db), sem
    tocar vault -- cada teste de write_vault decide o que fazer com ele."""

    def _generate(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "resumo": "um resumo",
            "tutorial": "um tutorial",
            "objetivos": ["a"],
            "provider": "ollama",
            "model": "lfm2:24b",
        }

    monkeypatch.setattr(knowledge.llm, "generate_structured", _generate)
    monkeypatch.setattr(knowledge.systemone, "systemone_decide", _fake_systemone_decide)

    def _embed(_t: str, **_k: Any) -> list[float]:
        return [0.1, 0.2]

    monkeypatch.setattr(knowledge.llm, "embed", _embed)
    monkeypatch.setattr(knowledge.llm, "EMBEDDING_MODEL", "mxbai-embed-large")

    session = FakeSession()
    monkeypatch.setattr(knowledge.db, "get_session", lambda: session)

    def fake_save_document(sess: Any, draft: Any, **kwargs: Any) -> FakeDoc:
        return FakeDoc(**draft)

    monkeypatch.setattr(knowledge.db, "save_document", fake_save_document)
    return session


def test_ingest_text_write_vault_false_skips_write(monkeypatch: pytest.MonkeyPatch):
    _ingest_text_happy_deps(monkeypatch)

    def _write_markdown_copy_boom(doc: Any, path: Any) -> dict[str, Any]:
        raise AssertionError("write_markdown_copy não deveria ser chamado")

    monkeypatch.setattr(
        knowledge.vault, "write_markdown_copy", _write_markdown_copy_boom
    )

    result = knowledge.ingest_text("conteúdo de teste", meta={"write_vault": False})
    assert result["ok"] is True
    assert result["vault"] == {
        "ok": True,
        "skipped": True,
        "reason": "write_vault=False",
    }


def test_ingest_text_write_vault_absent_keeps_current_behavior(
    monkeypatch: pytest.MonkeyPatch,
):
    """Sem `write_vault` no meta, o comportamento é idêntico ao atual --
    chama write_markdown_copy normalmente (regressão)."""
    _ingest_text_happy_deps(monkeypatch)

    calls: list[Any] = []

    def _write_markdown_copy(doc: Any, path: Any) -> dict[str, Any]:
        calls.append(path)
        return {"ok": True, "skipped": False, "path": "/vault/Knowledge/x.md"}

    monkeypatch.setattr(knowledge.vault, "write_markdown_copy", _write_markdown_copy)

    result = knowledge.ingest_text("conteúdo de teste")
    assert result["ok"] is True
    assert len(calls) == 1
    assert result["vault"]["path"] == "/vault/Knowledge/x.md"


def test_ingest_text_vault_doc_includes_objectives_ig_pk_llm_model_created_at(
    monkeypatch: pytest.MonkeyPatch,
):
    """Regressão (bug desde o commit inicial do projeto, a773f2c): o dict
    passado a `vault.write_markdown_copy` tinha só 9 campos, sem
    `objectives`/`ig_pk`/`llm_model`/`created_at` -- mesmo esses campos
    estando salvos corretamente no Postgres. Todo `.md` gerado por
    `ingest_text`/`ingest_video`/`ingest_audio` saía com '## Objetivos'
    vazio e frontmatter `ig_pk:`/`llm_model:` em branco."""
    _ingest_text_happy_deps(monkeypatch)

    captured: dict[str, Any] = {}

    def _write_markdown_copy(doc: Any, path: Any) -> dict[str, Any]:
        captured.update(doc)
        return {"ok": True, "skipped": False, "path": "/vault/Knowledge/x.md"}

    monkeypatch.setattr(knowledge.vault, "write_markdown_copy", _write_markdown_copy)

    result = knowledge.ingest_text(
        "conteúdo de teste",
        meta={"ig_pk": "999", "doc_type": "video", "media_kind": "mixed"},
    )
    assert result["ok"] is True
    assert captured["objectives"] == "a"
    assert captured["ig_pk"] == "999"
    assert captured["llm_model"] == "lfm2:24b"
    assert captured["created_at"] == "2026-01-01"
    assert captured["media_kind"] == "mixed"
    assert captured["duration_seconds"] is None


DURATION_SECONDS_RESUMO = 125.4


def test_ingest_text_video_summary_gets_duration_prefix(
    monkeypatch: pytest.MonkeyPatch,
):
    """Pedido do usuário (2026-10-10): resumo de post do tipo vídeo inclui
    a duração, formatada por código (não depende do LLM escrever certo)."""
    session = _ingest_text_happy_deps(monkeypatch)
    saved: dict[str, Any] = {}

    def fake_save_document(sess: Any, draft: Any, **kwargs: Any) -> FakeDoc:
        saved.update(draft)
        return FakeDoc(**draft)

    monkeypatch.setattr(knowledge.db, "save_document", fake_save_document)
    monkeypatch.setattr(
        knowledge.vault, "write_markdown_copy", _write_markdown_copy_noop
    )

    result = knowledge.ingest_text(
        "conteúdo de teste",
        meta={"doc_type": "video", "duration_seconds": DURATION_SECONDS_RESUMO},
    )
    assert result["ok"] is True
    assert saved["summary"] == "Vídeo de 2m05s. um resumo"
    assert session.closed is True


def test_ingest_text_non_video_summary_has_no_duration_prefix(
    monkeypatch: pytest.MonkeyPatch,
):
    _ingest_text_happy_deps(monkeypatch)
    saved: dict[str, Any] = {}

    def fake_save_document(sess: Any, draft: Any, **kwargs: Any) -> FakeDoc:
        saved.update(draft)
        return FakeDoc(**draft)

    monkeypatch.setattr(knowledge.db, "save_document", fake_save_document)
    monkeypatch.setattr(
        knowledge.vault, "write_markdown_copy", _write_markdown_copy_noop
    )

    result = knowledge.ingest_text(
        "conteúdo de teste",
        meta={"doc_type": "image", "duration_seconds": DURATION_SECONDS_RESUMO},
    )
    assert result["ok"] is True
    assert saved["summary"] == "um resumo"


def test_save_document_with_vault_doc_includes_objectives_ig_pk_llm_model(
    monkeypatch: pytest.MonkeyPatch,
):
    """Mesma regressão de
    test_ingest_text_vault_doc_includes_objectives_ig_pk_llm_model_created_at,
    só que no outro caminho que monta esse dict
    (`_save_document_with`, usado por `ingest_markdown`)."""
    session = FakeSession()
    monkeypatch.setattr(ingest.db, "get_session", lambda: session)

    def fake_save_document(sess: Any, draft: Any, **kwargs: Any) -> FakeDoc:
        return FakeDoc(**draft)

    monkeypatch.setattr(ingest.db, "save_document", fake_save_document)

    captured: dict[str, Any] = {}

    def _write_markdown_copy(doc: Any, path: Any) -> dict[str, Any]:
        captured.update(doc)
        return {"ok": True, "skipped": False, "path": "/vault/Knowledge/x.md"}

    monkeypatch.setattr(ingest.vault, "write_markdown_copy", _write_markdown_copy)

    draft: Any = {
        "type": "document",
        "source_url": None,
        "platform": "obsidian",
        "title": "x",
        "language": "pt",
        "transcription_text": "texto",
        "summary": "resumo",
        "tutorial": "tutorial",
        "objectives": "obj 1\nobj 2",
        "tags": ["a"],
        "raw_file_path": None,
        "llm_provider": None,
        "llm_model": "lfm2:24b",
        "ig_pk": "999",
    }
    result = ingest._save_document_with(draft)  # pyright: ignore[reportPrivateUsage]
    assert result["ok"] is True
    assert captured["objectives"] == "obj 1\nobj 2"
    assert captured["ig_pk"] == "999"
    assert captured["llm_model"] == "lfm2:24b"


def _write_markdown_copy_noop(doc: Any, path: Any) -> dict[str, Any]:
    return {"ok": True}


# Valores de teste pra metadados de engajamento -- nomeados pra ruff's
# PLR2004 não ler como número mágico sem explicação.
LIKES_COUNT = 42
COMMENTS_COUNT = 7
VIEWS_COUNT = 1000
DURATION_SECONDS = 12.5


def test_ingest_text_persists_engagement_metadata_when_present(
    monkeypatch: pytest.MonkeyPatch,
):
    _ingest_text_happy_deps(monkeypatch)
    published_at = datetime(2026, 1, 15, 10, 30, 0)

    captured: dict[str, Any] = {}

    def fake_save_document(sess: Any, draft: Any, **kwargs: Any) -> FakeDoc:
        captured.update(draft)
        return FakeDoc(**draft)

    monkeypatch.setattr(knowledge.db, "save_document", fake_save_document)
    monkeypatch.setattr(
        knowledge.vault, "write_markdown_copy", _write_markdown_copy_noop
    )

    knowledge.ingest_text(
        "conteúdo de teste",
        meta={
            "creator": "alguem",
            "views": VIEWS_COUNT,
            "likes": LIKES_COUNT,
            "comment_count": COMMENTS_COUNT,
            "duration_seconds": DURATION_SECONDS,
            "published_at": published_at,
        },
    )
    assert captured["creator"] == "alguem"
    assert captured["views"] == VIEWS_COUNT
    assert captured["likes"] == LIKES_COUNT
    assert captured["comment_count"] == COMMENTS_COUNT
    assert captured["duration_seconds"] == DURATION_SECONDS
    assert captured["published_at"] == published_at


def test_ingest_text_engagement_metadata_defaults_to_none(
    monkeypatch: pytest.MonkeyPatch,
):
    _ingest_text_happy_deps(monkeypatch)

    captured: dict[str, Any] = {}

    def fake_save_document(sess: Any, draft: Any, **kwargs: Any) -> FakeDoc:
        captured.update(draft)
        return FakeDoc(**draft)

    monkeypatch.setattr(knowledge.db, "save_document", fake_save_document)
    monkeypatch.setattr(
        knowledge.vault, "write_markdown_copy", _write_markdown_copy_noop
    )

    knowledge.ingest_text("conteúdo de teste")
    assert captured["creator"] is None
    assert captured["views"] is None
    assert captured["likes"] is None
    assert captured["comment_count"] is None
    assert captured["duration_seconds"] is None
    assert captured["published_at"] is None


def test_ingest_text_classifies_categoria_and_tipo_via_systemone(
    monkeypatch: pytest.MonkeyPatch,
):
    def _generate(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"ok": True, "resumo": "r", "tutorial": "", "objetivos": []}

    def _fake_decide(
        state: Any, questions: dict[str, Any], model: str, **_kwargs: Any
    ) -> dict[str, Any]:
        answers: dict[str, Any] = {}
        for key, pergunta in questions.items():
            if key == "categoria":
                answers[key] = {
                    "type": "choice",
                    "choice": "receitas",
                    "probabilities": {},
                }
            elif pergunta["type"] == "choice":
                answers[key] = {
                    "type": "choice",
                    "choice": "tutorial",
                    "probabilities": {},
                }
            else:
                answers[key] = {"type": "noul", "noul": 0.0}
        return {"ok": True, "model": model, "answers": answers}

    def _embed(_text: str, **_k: Any) -> list[float]:
        return [0.1]

    def _get_session() -> FakeSession:
        return FakeSession()

    def fake_save_document(sess: Any, draft: Any, **kwargs: Any) -> FakeDoc:
        saved_kwargs.update(draft)
        return FakeDoc(**draft)

    def _write_markdown_copy(doc: Any, path: Any) -> dict[str, Any]:
        return {"ok": True}

    monkeypatch.setattr(knowledge.llm, "generate_structured", _generate)
    monkeypatch.setattr(knowledge.systemone, "systemone_decide", _fake_decide)
    monkeypatch.setattr(knowledge.llm, "embed", _embed)
    monkeypatch.setattr(knowledge.llm, "EMBEDDING_MODEL", "mxbai-embed-large")
    monkeypatch.setattr(knowledge.db, "get_session", _get_session)

    saved_kwargs: dict[str, Any] = {}

    monkeypatch.setattr(knowledge.db, "save_document", fake_save_document)
    monkeypatch.setattr(knowledge.vault, "write_markdown_copy", _write_markdown_copy)

    result = knowledge.ingest_text("receita de bolo")
    assert result["ok"] is True
    assert "categoria:receitas" in result["tags"]
    assert "tipo:tutorial" in result["tags"]


def test_ingest_text_db_failure_rolls_back(monkeypatch: pytest.MonkeyPatch):
    def _generate(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "resumo": "r",
            "tutorial": "",
            "objetivos": [],
            "tags": [],
        }

    monkeypatch.setattr(knowledge.llm, "generate_structured", _generate)
    session = FakeSession()
    monkeypatch.setattr(knowledge.db, "get_session", lambda: session)

    def boom(sess: Any, **kwargs: Any) -> Any:
        raise RuntimeError("db down")

    monkeypatch.setattr(knowledge.db, "save_document", boom)
    result = knowledge.ingest_text("conteúdo")
    assert result["ok"] is False
    assert result["stage"] == "db"
    assert session.rolled_back is True
    assert session.closed is True


def test_search_empty_query():
    assert knowledge.search("  ") == {"ok": False, "error": "empty query"}


def test_search_delegates_to_db(monkeypatch: pytest.MonkeyPatch):
    session = FakeSession()
    monkeypatch.setattr(knowledge.db, "get_session", lambda: session)

    seen: dict[str, Any] = {}

    def _search_documents_mode(
        sess: Any, query: str, embed_fn: Any, top_k: int, embedding_model: str
    ) -> tuple[list[dict[str, Any]], str]:
        seen["embedding_model"] = embedding_model
        return [{"document_id": 1, "snippets": ["x"]}], "fts"

    monkeypatch.setattr(knowledge.db, "search_documents_mode", _search_documents_mode)
    result = knowledge.search("python")
    assert result["ok"] is True
    assert result["results"][0]["document_id"] == 1
    assert result.get("mode") == "fts"
    # A busca sempre filtra pelos vetores do modelo configurado.
    assert seen["embedding_model"] == query.llm.EMBEDDING_MODEL
    assert session.closed is True


def test_search_db_failure_returns_ok_false_not_raise(monkeypatch: pytest.MonkeyPatch):
    # search/ask are the most heavily used read tools -- a transient DB blip
    # must come back as {"ok": False, ...}, not an uncaught exception that
    # propagates as a raw 500/traceback through the MCP tool / REST endpoint.
    session = FakeSession()
    monkeypatch.setattr(knowledge.db, "get_session", lambda: session)

    def boom(
        sess: Any, query: str, embed_fn: Any, top_k: int, embedding_model: str
    ) -> Any:
        raise RuntimeError("db down")

    monkeypatch.setattr(knowledge.db, "search_documents_mode", boom)
    result = knowledge.search("python")
    assert result["ok"] is False
    assert "db down" in result["error"]
    assert session.closed is True


def test_ask_no_results_returns_canned_answer(monkeypatch: pytest.MonkeyPatch):
    def _search(query: str, top_k: int = 3) -> dict[str, Any]:
        return {"ok": True, "query": query, "results": []}

    monkeypatch.setattr(query, "search", _search)
    result = knowledge.ask("pergunta qualquer")
    assert result["ok"] is True
    assert result["sources"] == []
    assert "Nada encontrado" in result["answer"]


def test_ask_uses_llm_chat_with_context(monkeypatch: pytest.MonkeyPatch):
    def _search(query: str, top_k: int = 3) -> dict[str, Any]:
        return {
            "ok": True,
            "query": query,
            "results": [
                {
                    "document_id": 1,
                    "title": "Doc",
                    "source_url": "u",
                    "snippets": ["trecho"],
                }
            ],
        }

    monkeypatch.setattr(query, "search", _search)
    captured: dict[str, Any] = {}

    def fake_chat(prompt: str, **k: Any) -> str:
        captured["prompt"] = prompt
        return "resposta final"

    monkeypatch.setattr(knowledge.llm, "chat", fake_chat)
    result = knowledge.ask("o que é X?")
    assert result["ok"] is True
    assert result["answer"] == "resposta final"
    assert result["sources"] == [{"document_id": 1, "title": "Doc", "source_url": "u"}]
    assert "trecho" in captured["prompt"]


def test_export_search_requires_nothing_lists_latest(monkeypatch: pytest.MonkeyPatch):
    session = FakeSession()
    monkeypatch.setattr(knowledge.db, "get_session", lambda: session)

    class FakeExecResult:
        def scalars(self) -> "FakeExecResult":
            return self

        def all(self) -> list[FakeDoc]:
            return [
                FakeDoc(
                    title="A",
                    summary="s",
                    tutorial="t",
                    tags=["x"],
                    transcription_text="z",
                )
            ]

    def _execute(stmt: Any) -> FakeExecResult:
        return FakeExecResult()

    monkeypatch.setattr(session, "execute", _execute, raising=False)
    result = knowledge.export_search()
    assert result["ok"] is True
    assert result["total"] == 1
    assert result["documents"][0]["title"] == "A"


def test_export_documents_requires_ids():
    assert knowledge.export_documents([]) == {"ok": False, "error": "ids required"}


def test_export_documents_rejects_path_traversal_outside_output():
    # output_dir is caller-controlled over the unauthenticated REST API
    # (POST /knowledge/export) -- must not be able to point writes outside
    # {PROJECT_ROOT}/output, no matter how it tries.
    result = knowledge.export_documents([1], output_dir="../../etc")
    assert result["ok"] is False
    assert "output_dir" in result["error"]


def test_export_documents_rejects_absolute_path_outside_output():
    result = knowledge.export_documents([1], output_dir="/etc")
    assert result["ok"] is False
    assert "output_dir" in result["error"]


def test_export_documents_accepts_subdirectory_of_output(
    monkeypatch: pytest.MonkeyPatch,
):
    session = FakeSession()
    monkeypatch.setattr(knowledge.db, "get_session", lambda: session)

    class FakeExecResult:
        def scalars(self) -> "FakeExecResult":
            return self

        def all(self) -> list[FakeDoc]:
            return []

    def _execute(stmt: Any) -> FakeExecResult:
        return FakeExecResult()

    monkeypatch.setattr(session, "execute", _execute, raising=False)
    result = knowledge.export_documents([999], output_dir="output/kb-export/sub")
    assert result["ok"] is True


def test_export_documents_writes_to_the_validated_path_not_cwd(
    monkeypatch: pytest.MonkeyPatch,
):
    # Regression test: an earlier version validated `resolved` (anchored on
    # PROJECT_ROOT) but then called vault.write_markdown_copy(doc, output_dir)
    # with the RAW string -- which vault resolves against the process's CWD,
    # not PROJECT_ROOT. The check and the actual write used two different
    # bases that only agreed by accident (CWD == PROJECT_ROOT in dev/docker).
    # This test forces the FakeDoc to actually be found (so the write call is
    # reached, unlike the accept-path test above) and asserts the exact
    # argument vault.write_markdown_copy receives.
    session = FakeSession()
    monkeypatch.setattr(knowledge.db, "get_session", lambda: session)
    doc = FakeDoc(title="Found doc")

    class FakeExecResult:
        def scalars(self) -> "FakeExecResult":
            return self

        def all(self) -> list[FakeDoc]:
            return [doc]

    def _execute(stmt: Any) -> FakeExecResult:
        return FakeExecResult()

    monkeypatch.setattr(session, "execute", _execute, raising=False)

    captured: dict[str, Any] = {}

    def fake_write(document: dict[str, Any], vault_path: str) -> dict[str, Any]:
        captured["vault_path"] = vault_path
        return {"ok": True, "skipped": False, "path": f"{vault_path}/x.md"}

    monkeypatch.setattr(knowledge.vault, "write_markdown_copy", fake_write)

    result = knowledge.export_documents([1], output_dir="output/kb-export/sub")

    assert result["ok"] is True
    assert result["files"][0]["ok"] is True
    expected_path = Path(knowledge.settings.PROJECT_ROOT) / "output/kb-export/sub"
    expected = str(expected_path.resolve())
    assert captured["vault_path"] == expected
    # The bug this guards against: a raw relative string instead of the
    # PROJECT_ROOT-anchored absolute path.
    assert captured["vault_path"] != "output/kb-export/sub"


def test_export_documents_missing_id_reported_without_aborting(
    monkeypatch: pytest.MonkeyPatch,
):
    session = FakeSession()
    monkeypatch.setattr(knowledge.db, "get_session", lambda: session)

    class FakeExecResult:
        def scalars(self) -> "FakeExecResult":
            return self

        def all(self) -> list[FakeDoc]:
            return []  # nothing found

    def _execute(stmt: Any) -> FakeExecResult:
        return FakeExecResult()

    monkeypatch.setattr(session, "execute", _execute, raising=False)
    result = knowledge.export_documents([999])
    assert result["ok"] is True
    assert result["files"] == [{"id": 999, "ok": False, "error": "not found"}]


def test_reindex_calcula_vetor_com_o_mesmo_modelo_do_rotulo(
    monkeypatch: pytest.MonkeyPatch,
):
    # Regressão: o rótulo gravado vinha do parâmetro, mas o vetor era
    # calculado com o EMBEDDING_MODEL padrão.
    session = FakeSession()
    monkeypatch.setattr(knowledge.db, "get_session", lambda: session)
    embedded_with: list[str | None] = []

    def fake_embed(text: str, *, model: str | None = None) -> list[float]:
        embedded_with.append(model)
        return [0.0]

    def fake_reindex_all(sess: Any, embed_fn: Any, embedding_model: str) -> int:
        embed_fn("trecho")
        assert embedding_model == "outro-modelo"
        return 1

    monkeypatch.setattr(query.llm, "embed", fake_embed)
    monkeypatch.setattr(knowledge.db, "reindex_all", fake_reindex_all)
    assert knowledge.reindex(embedding_model="outro-modelo") == {
        "ok": True,
        "documents_reindexed": 1,
    }
    assert embedded_with == ["outro-modelo"]
