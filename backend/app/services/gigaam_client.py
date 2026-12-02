"""Client for the GigaAM ASR service (voice-bot stack on 109.202.9.107).

Same role as diar_client for the ASR_ENGINE=gigaam mode. The service runs
GigaAM v3 (Russian ASR) + pyannote speaker-diarization-3.1, both already
loaded in GPU memory, and exposes one WebSocket file pipeline:

  WS {ws}/ws/transcribe_file
    -> text  {"filename": ...}            meta (first frame)
    -> bin   audio bytes (any frame count)
    -> text  {"event": "end"}             stop receiving, start processing
    <- {"type":"status","message":"Receiving file"|"Diarizing"|"ASR"[,"total":N]}
    <- {"type":"segment","index":i,"total":N,"data":{start,end,speaker,text}}
    <- {"type":"done", text, segments}
    <- {"type":"error","message": ...}
"""
import asyncio
import json
import logging
import ssl
from dataclasses import dataclass
from pathlib import Path

import httpx
import websockets

from ..config import settings

logger = logging.getLogger("transcribe.gigaam")

_UPLOAD_CHUNK = 1024 * 1024  # file goes over WS in 1 MiB binary frames


# ---- Availability tracking (same pattern as diar_client) ---------------------
_available: bool = True


class GigaamUnavailableError(Exception):
    """Transport-level failure (service down / connection dropped) — retriable."""


async def health(timeout: float | None = None) -> bool:
    """True only if both the ASR model and the diarizer are loaded."""
    url = settings.gigaam_base_url.rstrip("/") + "/health"
    to = timeout if timeout is not None else settings.gigaam_health_timeout
    try:
        async with httpx.AsyncClient(
            timeout=to, verify=settings.gigaam_verify_ssl, follow_redirects=True
        ) as client:
            resp = await client.get(url)
        if resp.status_code != 200:
            return False
        data = resp.json()
        return bool(data.get("asr")) and bool(data.get("diarization"))
    except Exception:  # noqa: BLE001 — any transport error means "down"
        return False


async def refresh_health() -> bool:
    global _available
    ok = await health()
    if ok != _available:
        logger.info("GigaAM availability changed: %s -> %s", _available, ok)
    _available = ok
    return ok


def is_available() -> bool:
    return _available


@dataclass
class GigaamUpdate:
    status: str = "processing"  # processing | completed | failed
    progress: int = 0           # engine-side 0..100; processor maps to 5..90
    message: str = ""
    result_text: str | None = None
    result_segments: list | None = None
    error: str | None = None


def _convert_segment(seg: dict) -> dict:
    """Service format {start,end,speaker,text} in seconds -> our canonical
    {speaker,start_ms,end_ms,text} stored in DB and rendered by web/PDF."""
    try:
        start_ms = int(round(float(seg.get("start", 0)) * 1000))
        end_ms = int(round(float(seg.get("end", 0)) * 1000))
    except (TypeError, ValueError):
        start_ms = end_ms = None
    return {
        "speaker": seg.get("speaker"),
        "start_ms": start_ms,
        "end_ms": end_ms,
        "text": (seg.get("text") or "").strip(),
    }


def _ws_ssl_context():
    if not settings.gigaam_ws_url.startswith("wss"):
        return None
    ctx = ssl.create_default_context()
    if not settings.gigaam_verify_ssl:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


async def stream_recognize(file_path: Path):
    """Upload a file over WS and yield GigaamUpdate until completed/failed.

    Always terminates: a server-side error is yielded as a failed update, a
    transport failure raises GigaamUnavailableError (the caller parks the job
    for retry instead of failing it).
    """
    ws_url = f"{settings.gigaam_ws_url}/ws/transcribe_file"
    ssl_ctx = _ws_ssl_context()
    try:
        async with websockets.connect(
            ws_url, max_size=None, ssl=ssl_ctx,
            open_timeout=60, ping_interval=20, ping_timeout=60,
        ) as ws:
            await ws.send(json.dumps({
                "filename": file_path.name,
                "diarize": settings.gigaam_diarize,
            }))
            with open(file_path, "rb") as f:
                while True:
                    chunk = await asyncio.to_thread(f.read, _UPLOAD_CHUNK)
                    if not chunk:
                        break
                    await ws.send(chunk)
            await ws.send(json.dumps({"event": "end"}))

            async for raw_msg in ws:
                try:
                    data = json.loads(raw_msg)
                except json.JSONDecodeError:
                    continue
                mtype = data.get("type")
                if mtype == "segment":
                    total = max(1, int(data.get("total") or 1))
                    idx = int(data.get("index") or 0)
                    yield GigaamUpdate(
                        status="processing",
                        progress=min(90, 15 + int(idx / total * 75)),
                        message=f"Распознавание… {idx + 1}/{total}",
                    )
                elif mtype == "status":
                    msg = data.get("message") or ""
                    if "Diarizing" in msg:
                        yield GigaamUpdate(status="processing", progress=15,
                                           message="Разделение по спикерам…")
                    elif "ASR" in msg:
                        yield GigaamUpdate(status="processing", progress=15,
                                           message="Распознавание…")
                    else:
                        yield GigaamUpdate(status="processing", progress=10,
                                           message="Загрузка файла…")
                elif mtype == "done":
                    segments = [_convert_segment(s) for s in (data.get("segments") or [])]
                    yield GigaamUpdate(
                        status="completed",
                        progress=100,
                        result_text=(data.get("text") or "").strip(),
                        result_segments=segments,
                    )
                    return
                elif mtype == "error":
                    yield GigaamUpdate(
                        status="failed",
                        error=f"Сервис распознавания: {data.get('message')}",
                    )
                    return
            # socket closed without a terminal frame -> treat as unavailable
            raise GigaamUnavailableError("соединение закрыто до завершения задачи")
    except GigaamUnavailableError:
        raise
    except Exception as e:  # noqa: BLE001 — refused/dropped connection mid-way
        raise GigaamUnavailableError(f"нет связи с сервисом распознавания: {e}") from e
