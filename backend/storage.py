"""Emergent object storage (uploaded chart screenshots)."""
import os

import requests

STORAGE_BASE = (os.environ.get("INTEGRATION_PROXY_URL") or "").strip() or "https://integrations.emergentagent.com"
STORAGE_URL = STORAGE_BASE.rstrip("/") + "/objstore/api/v1/storage"
APP = "signal-trader"
_key = None


def init_storage(force: bool = False) -> str:
    global _key
    if _key and not force:
        return _key
    r = requests.post(f"{STORAGE_URL}/init", json={"emergent_key": os.environ["EMERGENT_LLM_KEY"]}, timeout=30)
    r.raise_for_status()
    _key = r.json()["storage_key"]
    return _key


def _call(method: str, path: str, **kw):
    for force in (False, True):
        r = requests.request(method, f"{STORAGE_URL}/objects/{path}", headers={"X-Storage-Key": init_storage(force), **kw.pop("headers", {})}, timeout=120, **kw)
        if r.status_code != 404 or force:
            r.raise_for_status()
            return r
    return r


def put_object(path: str, data: bytes, content_type: str) -> dict:
    return _call("PUT", path, data=data, headers={"Content-Type": content_type}).json()


def get_object(path: str) -> tuple:
    r = _call("GET", path)
    return r.content, r.headers.get("Content-Type", "application/octet-stream")


def delete_object(path: str) -> None:
    _call("DELETE", path)
