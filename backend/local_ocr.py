"""Local OCR (RapidOCR, ONNX, no paid API): reads the fixed-format Goodtrade card «Торговый сигнал» and is the fallback when the
vision provider fails (OpenAI 429 «no credits remaining», 23–24.12). Optional: without the package the bot works as before."""
import asyncio
import io
import logging
import os
import threading
import time

log = logging.getLogger("local_ocr")

THREADS = int(os.environ.get("LOCAL_OCR_THREADS", "2"))  # keeps the event loop and the 0.6-s entries free of CPU spikes
TIMEOUT_S = 25.0
_engine = None
_failed = None
_lock = threading.Lock()


def available() -> bool:
    if os.environ.get("LOCAL_OCR", "on").lower() in ("0", "off", "false"):
        return False
    try:
        import rapidocr  # noqa: F401
        return _failed is None
    except Exception:  # noqa: BLE001
        return False


def _load():
    global _engine, _failed
    with _lock:
        if _engine is not None:
            return _engine
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR
        try:
            _engine = RapidOCR(params={"Rec.lang_type": LangRec.ESLAV, "Rec.ocr_version": OCRVersion.PPOCRV5, "Rec.model_type": ModelType.MOBILE,
                                       "Global.use_cls": False, "Global.log_level": "warning",
                                       "EngineConfig.onnxruntime.intra_op_num_threads": THREADS,
                                       "EngineConfig.onnxruntime.inter_op_num_threads": 1})
        except Exception as e:  # noqa: BLE001
            _failed = f"{type(e).__name__}: {e}"[:200]
            raise
        return _engine


def _read_sync(data: bytes) -> str:
    from PIL import Image, ImageOps
    import numpy as np
    eng = _load()
    with Image.open(io.BytesIO(data)) as im:
        rgb = ImageOps.exif_transpose(im).convert("RGB")
        rgb.thumbnail((1800, 1800))
        arr = np.array(rgb)[:, :, ::-1]
    res = eng(arr)
    return "\n".join(str(t) for t in (getattr(res, "txts", None) or ()) if t)


async def read_text(data: bytes) -> str:
    """Text lines of the image, top to bottom ('' when OCR is not available)."""
    if not available():
        return ""
    t = time.time()
    try:
        out = await asyncio.wait_for(asyncio.to_thread(_read_sync, data), TIMEOUT_S)
        log.info("local OCR %.1f s, %d chars", time.time() - t, len(out))
        return out
    except Exception as e:  # noqa: BLE001
        log.warning("local OCR failed: %s", type(e).__name__)
        return ""


async def warm_up() -> None:
    """Load the models once in the background (first use downloads them), so the first card is read in ~1–2 s."""
    if not available():
        return
    try:
        await asyncio.to_thread(_load)
        log.info("local OCR ready")
    except Exception as e:  # noqa: BLE001
        log.warning("local OCR unavailable: %s", type(e).__name__)


def status() -> dict:
    return {"available": available(), "loaded": _engine is not None, "error": _failed}
