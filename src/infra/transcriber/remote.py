"""Transcrição remota: ffmpeg corta o áudio, Whisper do Workers AI transcreve.

Usado quando TRANSCRIBER_PROVIDER=workers_ai (worker na Oracle, sem GPU).
Devolve o MESMO formato de `AudioTranscriber.transcribe` (faster-whisper
local) -- `ok`, `text` com linhas `[a.aas - b.bbs] fala`, `segments`,
`language`, `duration`, e `sem_audio` quando o vídeo não tem faixa de áudio --
para que `workers.ig_worker` não precise saber qual dos dois rodou.

Por que cortar: o áudio vai em base64 no corpo JSON. mp3 mono 16 kHz a
32 kbps dá ~2,4 MB por 10 min, e um pedaço por requisição mantém o corpo
pequeno e a falha localizada (só aquele pedaço precisa ser refeito).

ffmpeg/ffprobe rodam com argv fixo, sem shell. O áudio cortado vive só num
diretório temporário apagado no fim.
"""

from __future__ import annotations

import json
import logging
import subprocess  # nosec B404 -- argv fixo, sem shell
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from core.settings.config import settings
from infra.llm import workers_ai

logger = logging.getLogger(__name__)

AUDIO_BITRATE = "32k"
SAMPLE_RATE = "16000"
FFPROBE_TIMEOUT = 30
FFMPEG_TIMEOUT = 600


@dataclass(frozen=True)
class Probe:
    has_audio: bool
    duration: float


def probe(path: str) -> Probe | None:
    """Faixa de áudio + duração numa chamada só do ffprobe. None = não deu
    para inspecionar (arquivo corrompido etc.)."""
    try:
        out = subprocess.run(  # nosec B603 B607 -- argv fixo, sem shell
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type:format=duration",
                "-of",
                "json",
                path,
            ],
            capture_output=True,
            text=True,
            timeout=FFPROBE_TIMEOUT,
            check=True,
        ).stdout
        data = cast(dict[str, Any], json.loads(out))
    except Exception as exc:
        logger.warning("ffprobe falhou em %s: %s", path, type(exc).__name__)
        return None
    streams = cast(list[dict[str, Any]], data.get("streams") or [])
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    fmt = cast(dict[str, Any], data.get("format") or {})
    try:
        duration = float(fmt.get("duration") or 0.0)
    except TypeError, ValueError:
        duration = 0.0
    return Probe(has_audio=has_audio, duration=duration)


def split_audio(path: str, out_dir: Path, chunk_seconds: int) -> list[Path]:
    """Extrai o áudio em pedaços mp3 mono 16 kHz de `chunk_seconds`."""
    subprocess.run(  # nosec B603 B607 -- argv fixo, sem shell
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-i",
            path,
            "-vn",
            "-ac",
            "1",
            "-ar",
            SAMPLE_RATE,
            "-c:a",
            "libmp3lame",
            "-b:a",
            AUDIO_BITRATE,
            "-f",
            "segment",
            "-segment_time",
            str(chunk_seconds),
            str(out_dir / "chunk_%04d.mp3"),
        ],
        capture_output=True,
        timeout=FFMPEG_TIMEOUT,
        check=True,
    )
    return sorted(out_dir.glob("chunk_*.mp3"))


TranscribeFn = Callable[..., dict[str, Any]]


@dataclass
class RemoteTranscriber:
    model: str
    language: str = "pt"
    chunk_seconds: int = 600
    # Injetáveis (os testes trocam por fakes; produção usa ffmpeg + Workers AI).
    probe_fn: Callable[[str], Probe | None] = probe
    split_fn: Callable[[str, Path, int], list[Path]] = split_audio
    transcribe_fn: TranscribeFn = field(default=workers_ai.transcribe_audio)

    def transcribe(self, video_path: str | Path) -> dict[str, Any]:
        path = str(video_path)
        if not Path(path).exists():
            return {"ok": False, "error": f"File not found: {path}"}
        info = self.probe_fn(path)
        if info is not None and not info.has_audio:
            logger.info("%s não tem faixa de áudio; sem fala a transcrever", path)
            return {
                "ok": True,
                "text": "",
                "segments": [],
                "language": self.language,
                "language_probability": 0.0,
                "duration": info.duration,
                "sem_audio": True,
            }
        duration = info.duration if info else 0.0
        try:
            with tempfile.TemporaryDirectory(prefix="igaudio_") as tmp:
                chunks = self.split_fn(path, Path(tmp), self.chunk_seconds)
                segments = self._transcribe_chunks(chunks, duration)
        except workers_ai.WorkersAIError as exc:
            return {"ok": False, "error": f"Transcription failed: {exc}"}
        except (subprocess.SubprocessError, OSError) as exc:
            return {
                "ok": False,
                "error": f"Transcription failed: ffmpeg ({type(exc).__name__})",
            }
        lines = [f"[{s['start']:.2f}s - {s['end']:.2f}s] {s['text']}" for s in segments]
        return {
            "ok": True,
            "text": "\n".join(lines),
            "segments": segments,
            "language": self.language,
            "language_probability": 1.0,
            "duration": duration,
        }

    def _transcribe_chunks(
        self, chunks: list[Path], duration: float
    ) -> list[dict[str, Any]]:
        segments: list[dict[str, Any]] = []
        for index, chunk in enumerate(chunks):
            offset = index * self.chunk_seconds
            seconds = (
                min(self.chunk_seconds, max(duration - offset, 0.0))
                if duration
                else float(self.chunk_seconds)
            )
            result = self.transcribe_fn(
                workers_ai.AudioChunk(data=chunk.read_bytes(), seconds=seconds),
                model=self.model,
                language=self.language,
            )
            segments += _segments_from(result, offset=offset, seconds=seconds)
        return segments


def _segments_from(
    result: dict[str, Any], *, offset: float, seconds: float
) -> list[dict[str, Any]]:
    """Segmentos com tempo absoluto. Sem `segments` na resposta, o pedaço
    inteiro vira um segmento com o `text`."""
    raw = result.get("segments")
    out: list[dict[str, Any]] = []
    if isinstance(raw, list):
        for seg in cast(list[Any], raw):
            if not isinstance(seg, dict):
                continue
            s = cast(dict[str, Any], seg)
            text = str(s.get("text") or "").strip()
            if not text:
                continue
            out.append(
                {
                    "start": offset + float(s.get("start") or 0.0),
                    "end": offset + float(s.get("end") or 0.0),
                    "text": text,
                }
            )
    if out:
        return out
    text = str(result.get("text") or "").strip()
    return [{"start": offset, "end": offset + seconds, "text": text}] if text else []


def from_settings() -> RemoteTranscriber:
    return RemoteTranscriber(
        model=settings.WHISPER_REMOTE_MODEL,
        language=settings.WHISPER_LANGUAGE,
        chunk_seconds=settings.WHISPER_CHUNK_SECONDS,
    )
