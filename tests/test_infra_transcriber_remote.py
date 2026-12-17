"""Transcritor remoto (Whisper no Workers AI) -- ffmpeg/ffprobe e a API são
substituídos por fakes; o formato de saída tem de ser o do faster-whisper."""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from pathlib import Path
from typing import Any

import pytest

from infra.llm import workers_ai
from infra.transcriber.remote import Probe, RemoteTranscriber, probe, split_audio

CHUNK = 600
DURATION = 900.0
SECOND_CHUNK_SECONDS = 300.0


def _video(tmp_path: Path) -> str:
    p = tmp_path / "v.mp4"
    p.write_bytes(b"fake")
    return str(p)


def _split(n: int) -> Any:
    def split(path: str, out_dir: Path, chunk_seconds: int) -> list[Path]:
        files: list[Path] = []
        for i in range(n):
            f = out_dir / f"chunk_{i:04d}.mp3"
            f.write_bytes(bytes([i]))
            files.append(f)
        return files

    return split


def test_junta_pedacos_com_tempo_absoluto(tmp_path: Path) -> None:
    calls: list[workers_ai.AudioChunk] = []

    def fake(chunk: workers_ai.AudioChunk, **kw: Any) -> dict[str, Any]:
        calls.append(chunk)
        i = len(calls) - 1
        return {"text": "x", "segments": [{"start": 1.0, "end": 2.5, "text": f"p{i}"}]}

    t = RemoteTranscriber(
        model="@cf/fake/whisper",
        chunk_seconds=CHUNK,
        probe_fn=lambda _p: Probe(has_audio=True, duration=DURATION),
        split_fn=_split(2),
        transcribe_fn=fake,
    )
    out = t.transcribe(_video(tmp_path))
    assert out["ok"] is True
    assert out["text"] == "[1.00s - 2.50s] p0\n[601.00s - 602.50s] p1"
    assert out["duration"] == DURATION
    # O 2o pedaço só tem 300 s de áudio: é isso que vai para o ledger.
    assert [c.seconds for c in calls] == [float(CHUNK), SECOND_CHUNK_SECONDS]


def _reply(text: Any) -> Any:
    def fake(chunk: workers_ai.AudioChunk, **kw: Any) -> dict[str, Any]:
        return {"text": text}

    return fake


def test_sem_segments_usa_texto_do_pedaco(tmp_path: Path) -> None:
    t = RemoteTranscriber(
        model="m",
        probe_fn=lambda _p: Probe(has_audio=True, duration=10.0),
        split_fn=_split(1),
        transcribe_fn=_reply(" olá mundo "),
    )
    out = t.transcribe(_video(tmp_path))
    assert out["text"] == "[0.00s - 10.00s] olá mundo"


def test_video_sem_audio_nao_chama_a_api(tmp_path: Path) -> None:
    def never(*a: Any, **k: Any) -> dict[str, Any]:
        raise AssertionError("não devia transcrever")

    t = RemoteTranscriber(
        model="m",
        probe_fn=lambda _p: Probe(has_audio=False, duration=12.0),
        split_fn=_split(1),
        transcribe_fn=never,
    )
    out = t.transcribe(_video(tmp_path))
    assert out["ok"] is True
    assert out["sem_audio"] is True
    assert out["text"] == ""


def test_erro_da_api_vira_ok_false(tmp_path: Path) -> None:
    def fail(*a: Any, **k: Any) -> dict[str, Any]:
        raise workers_ai.WorkersAIQuotaError("quota")

    t = RemoteTranscriber(
        model="m",
        probe_fn=lambda _p: Probe(has_audio=True, duration=5.0),
        split_fn=_split(1),
        transcribe_fn=fail,
    )
    out = t.transcribe(_video(tmp_path))
    assert out["ok"] is False
    assert "quota" in out["error"]


def test_arquivo_inexistente(tmp_path: Path) -> None:
    out = RemoteTranscriber(model="m").transcribe(str(tmp_path / "nada.mp4"))
    assert out["ok"] is False


@pytest.mark.parametrize("raw", [None, "x"])
def test_ffmpeg_ausente_ou_quebrado_nao_estoura(tmp_path: Path, raw: Any) -> None:
    def broken(path: str, out_dir: Path, chunk_seconds: int) -> list[Path]:
        raise FileNotFoundError("ffmpeg")

    t = RemoteTranscriber(
        model="m",
        probe_fn=lambda _p: None,
        split_fn=broken,
        transcribe_fn=_reply(raw),
    )
    out = t.transcribe(_video(tmp_path))
    assert out["ok"] is False
    assert "ffmpeg" in out["error"]


needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe não instalados",
)
REAL_SECONDS = 5
REAL_CHUNK = 2
REAL_CHUNKS_EXPECTED = 3  # ceil(5 / 2)


@needs_ffmpeg
def test_ffmpeg_real_corta_e_ffprobe_le(tmp_path: Path) -> None:
    """Integração com o ffmpeg de verdade (sem rede): tom de 5 s em vídeo
    preto -> 3 pedaços de até 2 s; vídeo sem áudio -> has_audio False."""
    com_audio = tmp_path / "a.mp4"
    sem_audio = tmp_path / "b.mp4"
    base = ["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi"]
    video = ["-i", f"color=c=black:s=32x32:d={REAL_SECONDS}"]
    subprocess.run(  # nosec B603 B607
        [
            *base,
            *video,
            "-f",
            "lavfi",
            "-i",
            f"sine=d={REAL_SECONDS}",
            "-shortest",
            str(com_audio),
        ],
        check=True,
    )
    subprocess.run([*base, *video, str(sem_audio)], check=True)  # nosec B603 B607

    info = probe(str(com_audio))
    assert info is not None
    assert info.has_audio is True
    assert info.duration == pytest.approx(REAL_SECONDS, abs=0.5)
    sem = probe(str(sem_audio))
    assert sem is not None
    assert sem.has_audio is False

    out_dir = tmp_path / "chunks"
    out_dir.mkdir()
    chunks = split_audio(str(com_audio), out_dir, REAL_CHUNK)
    assert len(chunks) == REAL_CHUNKS_EXPECTED
    assert all(c.stat().st_size > 0 for c in chunks)
