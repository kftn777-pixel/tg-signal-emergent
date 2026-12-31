"""Read-only study of a public channel's media (the trader's lesson videos / voice notes) via the signed-in Telegram session.

GET /api/tg/media?chat=<username>&id=<post>&kind=transcript|frames|frame|audio|raw
kind=raw returns bytes [offset, offset+limit) of the original file (offset multiple of 1 MiB, limit ≤ 16 MiB) for
studying it elsewhere when the server has no ffmpeg; nothing is stored for raw reads.
The first call for a post starts one background job on the server: the file is downloaded into a temp dir (size/duration
caps), ffmpeg extracts mono audio (Whisper in ≤10-minute chunks with the app's speech key) and JPEG frames (every `every`
seconds + scene changes). Only these derived artefacts are kept (db.tg_media_jobs / db.tg_media_blobs) and served back;
the original file is deleted. Never joins, posts, reacts or edits anything; per-user rate limit; auth required."""
import asyncio
import io
import logging
import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pymongo import ReturnDocument

from auth import get_current_user
from db import db
from hub import tg_for

log = logging.getLogger("tg_media_read")
router = APIRouter(prefix="/api/tg")
USERNAME = re.compile(r"^@?[A-Za-z][A-Za-z0-9_]{4,31}$")
MAX_BYTES = 300 * 1024 * 1024
MAX_DURATION_S = 30 * 60
DOWNLOAD_TIMEOUT_S = 15 * 60
CHUNK_S = 600
MAX_FRAMES = 200
MAX_SCENE_FRAMES = 80
SCENE = 0.3
STALE_S = 40 * 60
RATE_PER_MIN = 30
KINDS = ("transcript", "frames", "frame", "audio", "raw")
RAW_ALIGN = 1024 * 1024
RAW_MAX = 16 * 1024 * 1024
PROMPT = ("Обучающее видео трейдера бинарных опционов Pocket Option: ценовые уровни, поддержка, сопротивление, тень свечи, "
          "импульс, коррекция, перекрытие, мартингейл, сессия, OTC, минутная свеча, вход с новой минуты.")
_running: dict = {}
_indexed = {"ok": False}


async def _limit(uid: str) -> None:
    if not _indexed["ok"]:
        await db.tg_media_limits.create_index("expires_at", expireAfterSeconds=0)
        _indexed["ok"] = True
    t = datetime.now(timezone.utc)
    row = await db.tg_media_limits.find_one_and_update(
        {"_id": f"{uid}:{int(t.timestamp() // 60)}"},
        {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": t + timedelta(minutes=2)}},
        upsert=True, return_document=ReturnDocument.AFTER)
    if row["count"] > RATE_PER_MIN:
        raise HTTPException(429, f"Не более {RATE_PER_MIN} запросов медиа в минуту")


def job_id(uid: str, chat: str, mid: int, every: int) -> str:
    return f"{uid}:{chat.lstrip('@').lower()}:{mid}:{every}"


async def _run(args: list, timeout: float) -> tuple:
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise ValueError(f"{args[0]}: слишком долго")
    if proc.returncode != 0:
        raise ValueError(f"{args[0]} rc={proc.returncode}: {err.decode(errors='ignore')[-200:]}")
    return out, err


async def duration(path: str) -> float:
    if not shutil.which("ffprobe"):
        return 0.0
    out, _ = await _run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path], 60)
    try:
        return float(out.decode().strip())
    except ValueError:
        return 0.0


PTS = re.compile(r"pts_time:([0-9.]+)")


async def frames(path: str, out_dir: str, every: int, dur: float) -> list:
    """Periodic frames (one per `every` s) + scene-change frames (ffmpeg scene score > SCENE), each with its time in s."""
    scale = "scale='min(1280,iw)':-2"
    got = []
    for tag, sel, cap in (("p", f"isnan(prev_selected_t)+gte(t-prev_selected_t\\,{every})", MAX_FRAMES),
                          ("s", f"gt(scene\\,{SCENE})", MAX_SCENE_FRAMES)):
        _, err = await _run(["ffmpeg", "-y", "-hide_banner", "-i", path, "-an", "-vf", f"select='{sel}',showinfo,{scale}",
                             "-vsync", "vfr", "-frames:v", str(cap), "-q:v", "4", os.path.join(out_dir, f"{tag}_%04d.jpg")],
                            max(600, dur * 3))
        times = [float(x) for x in PTS.findall(err.decode(errors="ignore"))]
        for k, t in enumerate(times[:cap], 1):
            f = os.path.join(out_dir, f"{tag}_{k:04d}.jpg")
            if os.path.exists(f):
                got.append({"t": round(t, 2), "scene": tag == "s", "file": f})
    periodic = [g["t"] for g in got if not g["scene"]]
    keep = [g for g in got if not g["scene"] or all(abs(g["t"] - p) > 1.5 for p in periodic)]
    keep.sort(key=lambda g: g["t"])
    return keep[:MAX_FRAMES]


async def transcribe(audio_path: str, dur: float) -> dict:
    from emergentintegrations.llm.openai import OpenAISpeechToText
    from llm_cfg import stt_key
    stt = OpenAISpeechToText(api_key=stt_key())
    segs, texts = [], []
    start = 0.0
    while start < max(dur, 1.0):
        part = audio_path + f".{int(start)}.mp3"
        await _run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(start), "-t", str(CHUNK_S), "-i", audio_path, "-c", "copy", part], 120)
        with open(part, "rb") as fh:
            buf = io.BytesIO(fh.read())
        buf.name = "chunk.mp3"
        r = await stt.transcribe(file=buf, model="whisper-1", response_format="verbose_json", language="ru", prompt=PROMPT,
                                 timestamp_granularities=["segment"])
        for s in getattr(r, "segments", None) or []:
            g = (lambda k: s.get(k) if isinstance(s, dict) else getattr(s, k, None))
            segs.append({"start": round(start + float(g("start") or 0), 2), "end": round(start + float(g("end") or 0), 2),
                         "text": (g("text") or "").strip()})
        texts.append((getattr(r, "text", "") or "").strip())
        start += CHUNK_S
    return {"text": "\n".join(t for t in texts if t), "segments": segs, "chunks": len(texts), "chunk_s": CHUNK_S}


async def _message(tg, chat: str, mid: int):
    from telethon.tl.types import Channel
    entity = await tg.client.get_entity("@" + chat.lstrip("@"))
    if not isinstance(entity, Channel) or not entity.broadcast or not entity.username:
        raise HTTPException(400, "Нужен публичный канал Telegram (не личный чат или группа)")
    msg = await tg.client.get_messages(entity, ids=mid)
    if msg is None or getattr(msg, "document", None) is None:
        raise HTTPException(404, "В посте нет видео/аудио файла")
    return msg


def meta(msg) -> dict:
    doc = msg.document
    dur = None
    for a in getattr(doc, "attributes", None) or []:
        if getattr(a, "duration", None):
            dur = float(a.duration)
    return {"size": int(getattr(doc, "size", 0) or 0), "mime": getattr(doc, "mime_type", None), "duration": dur,
            "date": msg.date.isoformat() if getattr(msg, "date", None) else None, "text": getattr(msg, "raw_text", None) or ""}


def msg_duration(msg):
    return meta(msg)["duration"]


async def raw(tg, chat: str, mid: int, offset: int, limit: int) -> Response:
    msg = await tg.guarded(lambda: _message(tg, chat, mid))
    m = meta(msg)
    check_caps(m)
    if offset >= m["size"]:
        raise HTTPException(416, "offset за концом файла")
    want = min(limit, m["size"] - offset)
    buf = bytearray()

    async def read():
        async for chunk in tg.client.iter_download(msg.document, offset=offset, request_size=512 * 1024, chunk_size=512 * 1024):
            buf.extend(chunk)
            if len(buf) >= want:
                break

    await asyncio.wait_for(tg.guarded(read), 300)
    return Response(content=bytes(buf[:want]), media_type="application/octet-stream",
                    headers={"X-File-Size": str(m["size"]), "X-Offset": str(offset), "X-Mime": str(m["mime"] or "")})


def check_caps(m: dict) -> None:
    if m["size"] > MAX_BYTES:
        raise HTTPException(413, f"Файл {m['size'] // 1048576} МБ больше лимита {MAX_BYTES // 1048576} МБ")
    if m["duration"] and m["duration"] > MAX_DURATION_S:
        raise HTTPException(413, f"Длительность {m['duration']:.0f} с больше лимита {MAX_DURATION_S} с")


async def _job(jid: str, tg, msg, every: int) -> None:
    from bson import Binary
    tmp = tempfile.mkdtemp(prefix="tgmedia_")
    try:
        if not shutil.which("ffmpeg"):
            raise ValueError("на сервере нет ffmpeg — используйте kind=raw и разбор вне сервера")
        await db.tg_media_jobs.update_one({"_id": jid}, {"$set": {"step": "download"}})
        src = await asyncio.wait_for(tg.guarded(lambda: tg.client.download_media(msg, file=os.path.join(tmp, "src"))), DOWNLOAD_TIMEOUT_S)
        if not src or not os.path.exists(src) or os.path.getsize(src) > MAX_BYTES + 1024:
            raise ValueError("файл не скачан или больше лимита")
        dur = await duration(src) or float(msg_duration(msg) or 0)
        audio = os.path.join(tmp, "audio.mp3")
        await db.tg_media_jobs.update_one({"_id": jid}, {"$set": {"step": "audio", "probe_duration": dur}})
        await _run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", "-f", "mp3", audio], 600)
        with open(audio, "rb") as fh:
            await db.tg_media_blobs.replace_one({"_id": f"{jid}:audio"}, {"_id": f"{jid}:audio", "job": jid, "mime": "audio/mpeg",
                                                                          "data": Binary(fh.read())}, upsert=True)
        idx = []
        if (msg.document.mime_type or "").startswith("video/"):
            await db.tg_media_jobs.update_one({"_id": jid}, {"$set": {"step": "frames"}})
            for n, f in enumerate(await frames(src, tmp, every, dur), 1):
                with open(f["file"], "rb") as fh:
                    data = fh.read()
                await db.tg_media_blobs.replace_one({"_id": f"{jid}:f{n}"}, {"_id": f"{jid}:f{n}", "job": jid, "mime": "image/jpeg",
                                                                             "data": Binary(data)}, upsert=True)
                idx.append({"n": n, "t": f["t"], "scene": f["scene"], "bytes": len(data)})
        os.remove(src)
        await db.tg_media_jobs.update_one({"_id": jid}, {"$set": {"step": "transcribe", "frames": idx}})
        tr = await transcribe(audio, dur)
        await db.tg_media_jobs.update_one({"_id": jid}, {"$set": {"state": "done", "step": None, "transcript": tr,
                                                                   "finished_at": time.time()}})
    except Exception as e:  # noqa: BLE001 — the job reports its own failure
        log.warning("tg media job %s: %s", jid, type(e).__name__)
        await db.tg_media_jobs.update_one({"_id": jid}, {"$set": {"state": "error", "error": f"{type(e).__name__}: {e}"[:300],
                                                                   "finished_at": time.time()}})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        _running.pop(jid, None)


def public(job: dict) -> dict:
    return {k: job.get(k) for k in ("state", "step", "error", "meta", "frames", "transcript", "started_at", "finished_at", "every", "probe_duration")}


@router.get("/media")
async def media(chat: str = Query(..., max_length=33), id: int = Query(..., ge=1, le=2_147_483_647),
                kind: str = Query("transcript"), n: int = Query(0, ge=0, le=MAX_FRAMES), every: int = Query(7, ge=3, le=30),
                retry: bool = False, offset: int = Query(0, ge=0), limit: int = Query(RAW_MAX, ge=1, le=RAW_MAX), u: dict = Depends(get_current_user)):
    if not USERNAME.fullmatch(chat):
        raise HTTPException(422, "Укажите публичный username канала")
    if kind not in KINDS:
        raise HTTPException(422, "kind: " + ", ".join(KINDS))
    uid = u["user_id"]
    await _limit(uid)
    if kind == "raw":
        if offset % RAW_ALIGN:
            raise HTTPException(422, "offset кратен 1 МиБ")
        tg = tg_for(uid)
        if not tg.authorized:
            raise HTTPException(400, "Telegram не подключен")
        try:
            return await raw(tg, chat, id, offset, limit)
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, f"Не удалось прочитать файл: {type(e).__name__}") from e
    jid = job_id(uid, chat, id, every)
    job = await db.tg_media_jobs.find_one({"_id": jid})
    if kind in ("frame", "audio"):
        if not job or job.get("state") not in ("done", "running"):
            raise HTTPException(404, "Сначала запустите разбор: kind=transcript")
        blob = await db.tg_media_blobs.find_one({"_id": f"{jid}:{'audio' if kind == 'audio' else 'f' + str(n)}"})
        if not blob:
            raise HTTPException(404, "Нет такого кадра/аудио (ещё готовится?)")
        return Response(content=bytes(blob["data"]), media_type=blob["mime"])
    stale = job and job.get("state") == "running" and time.time() - float(job.get("started_at") or 0) > STALE_S and jid not in _running
    if job and not stale and (job.get("state") in ("done", "running") or not retry):
        return public(job)  # a failed job stays visible with its error until retry=true
    if _running:
        raise HTTPException(429, "Уже идёт разбор другого файла — повторите позже")
    tg = tg_for(uid)
    if not tg.authorized:
        raise HTTPException(400, "Telegram не подключен")
    try:
        msg = await tg.guarded(lambda: _message(tg, chat, id))
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Не удалось прочитать публичный канал: {type(e).__name__}") from e
    m = meta(msg)
    check_caps(m)
    doc = {"_id": jid, "user_id": uid, "chat": chat.lstrip("@").lower(), "msg_id": id, "every": every, "state": "running",
           "step": "queued", "meta": m, "started_at": time.time(), "frames": [], "transcript": None, "error": None}
    await db.tg_media_jobs.replace_one({"_id": jid}, doc, upsert=True)
    await db.tg_media_blobs.delete_many({"job": jid})
    _running[jid] = asyncio.ensure_future(_job(jid, tg, msg, every))
    return public(doc)
