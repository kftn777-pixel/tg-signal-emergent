import asyncio
import html
import json
import re
import time
import logging
import httpx
from db import db, now, iso

log = logging.getLogger("youtube")

H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
     "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"}
PREFILTER = re.compile(r"([A-Z]{3}\s*/?\s*[A-Z]{3}|OTC|ОТС|call|put|вверх|вниз|выше|ниже|up|down|buy|sell|перекр|🔼|🔽|⬆|⬇|📈|📉)", re.I)
STAFF = ("owner", "moderator", "владелец", "модератор")


def _client():
    return httpx.AsyncClient(headers=H, timeout=20, follow_redirects=True, cookies={"CONSENT": "YES+1"})


def normalize_link(link: str) -> str:
    s = link.strip()
    if s.startswith("@"):
        return f"https://www.youtube.com/{s}"
    if not s.startswith("http"):
        s = "https://" + s
    return s


async def resolve_channel(link: str) -> dict:
    url = normalize_link(link)
    async with _client() as c:
        r = await c.get(url)
    m = (re.search(r'"externalId":"(UC[\w-]{22})"', r.text) or re.search(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"', r.text)
         or re.search(r'"videoDetails":\{.{0,3000}?"channelId":"(UC[\w-]{22})"', r.text) or re.search(r'"channelId":"(UC[\w-]{22})"', r.text))
    if not m:
        raise RuntimeError("Не удалось определить YouTube-канал по ссылке")
    curl = f"https://www.youtube.com/channel/{m.group(1)}"
    if any(x in url for x in ("/watch", "youtu.be", "/live/", "/shorts/")):
        async with _client() as c:
            r = await c.get(curl)
    title = re.search(r'<meta property="og:title" content="([^"]+)"', r.text)
    return {"id": f"yt:{m.group(1)}", "title": html.unescape(title.group(1)) if title else m.group(1), "url": curl}


async def find_live(channel_url: str):
    for _ in range(3):
        vid = await _find_live_once(channel_url)
        if vid:
            return vid
        await asyncio.sleep(2)
    return None


def _player_details(text: str):
    i = text.find("ytInitialPlayerResponse = ")
    if i < 0:
        return None
    try:
        pr, _ = json.JSONDecoder().raw_decode(text[i + len("ytInitialPlayerResponse = "):])
    except ValueError:
        return None
    return pr.get("videoDetails") or {}


async def _is_own_live(c, vid: str, cid: str) -> bool:
    # The channel /live page may show someone else's recommended stream; trust only the watch page owner.
    t = (await c.get(f"https://www.youtube.com/watch?v={vid}")).text
    vd = _player_details(t) or {}
    if vd.get("channelId"):
        return bool(vd.get("isLive")) and vd["channelId"] == cid
    owner = re.search(r'"videoOwnerRenderer".{0,1500}?"browseId":"(UC[\w-]{22})"', t)
    return bool(owner) and owner.group(1) == cid and '"isLive":true' in t


async def _find_live_once(channel_url: str):
    cid = channel_url.rstrip("/").split("/")[-1]
    async with _client() as c:
        r = await c.get(channel_url.rstrip("/") + "/live")
        vd = _player_details(r.text)
        if vd:
            return vd.get("videoId") if vd.get("isLive") and vd.get("channelId") == cid else None
        cands = [m.group(1) for m in (
            re.search(r'"currentVideoEndpoint":\{.{0,600}?"url":"/watch\?v=([\w-]{11})', r.text),
            re.search(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([\w-]{11})"', r.text)) if m]
        for vid in dict.fromkeys(cands):
            if await _is_own_live(c, vid, cid):
                return vid
    return None


class ChatMonitor:
    def __init__(self, cid: str, url: str, on_message):
        self.cid, self.url, self.on_message = cid, url, on_message
        self.state = {"live": False, "video_id": None, "error": None, "checked_at": None, "messages": 0}
        self.chat_all = False
        self.task = asyncio.create_task(self.run())

    async def run(self):
        while True:
            try:
                vid = await find_live(self.url)
                self.state.update(live=bool(vid), video_id=vid, checked_at=iso(), error=None)
                if vid:
                    await self.live_session(vid)
            except asyncio.CancelledError:
                return
            except Exception as e:
                self.state.update(error=str(e)[:200], checked_at=iso())
                log.warning("yt %s: %s", self.cid, e)
            await asyncio.sleep(60)

    async def live_session(self, vid: str):
        await self.poll_chat(vid)

    async def poll_chat(self, vid: str):
        async with _client() as c:
            r = await c.get(f"https://www.youtube.com/live_chat?is_popout=1&v={vid}")
            key = re.search(r'"INNERTUBE_API_KEY":"([^"]+)"', r.text)
            ver = re.search(r'"clientVersion":"([^"]+)"', r.text)
            cont = re.search(r'"continuation":"([^"]+)"', r.text)
            if not (key and ver and cont):
                raise RuntimeError("Чат эфира недоступен")
            key, ver, cont = key.group(1), ver.group(1), cont.group(1)
            first, misses, recheck = True, 0, time.time() + 120
            while cont:
                if time.time() > recheck:
                    recheck = time.time() + 120
                    if await find_live(self.url) != vid:
                        return
                body = {"context": {"client": {"clientName": "WEB", "clientVersion": ver}}, "continuation": cont}
                j = (await c.post(f"https://www.youtube.com/youtubei/v1/live_chat/get_live_chat?key={key}&prettyPrint=false", json=body)).json()
                lc = j.get("continuationContents", {}).get("liveChatContinuation")
                if not lc:
                    misses += 1
                    if misses > 3:
                        return
                    await asyncio.sleep(5)
                    continue
                misses = 0
                if not first:
                    for a in lc.get("actions", []):
                        await self._handle(a)
                first = False
                cs = (lc.get("continuations") or [{}])[0]
                cd = cs.get("invalidationContinuationData") or cs.get("timedContinuationData") or cs.get("reloadContinuationData") or {}
                cont = cd.get("continuation")
                await asyncio.sleep(max(2.0, min(cd.get("timeoutMs", 5000) / 1000, 8)))

    async def _handle(self, a: dict):
        it = a.get("addChatItemAction", {}).get("item", {}).get("liveChatTextMessageRenderer")
        if not it:
            return
        text = "".join(r.get("text", "") or r.get("emoji", {}).get("shortcuts", [""])[0] for r in it.get("message", {}).get("runs", []))
        badges = " ".join((b.get("liveChatAuthorBadgeRenderer", {}).get("tooltip") or "").lower() for b in it.get("authorBadges", []))
        if not self.chat_all and not any(s in badges for s in STAFF):
            return
        if not text or not PREFILTER.search(text):
            return
        ts = int(it.get("timestampUsec", time.time() * 1e6)) / 1e6
        self.state["messages"] += 1
        await self.on_message(self.cid, text, ts, any(s in badges for s in STAFF))

    def stop(self):
        self.task.cancel()


monitors: dict = {}


async def sync(on_message) -> None:
    wanted = {}
    async for s in db.settings.find({"yt_channels.0": {"$exists": True}}, {"yt_channels": 1, "focus": 1}):
        for ch in s["yt_channels"]:
            if s.get("focus") and s["focus"]["id"] != ch["id"]:
                continue
            w = wanted.setdefault(ch["id"], {"url": ch["url"], "chat_all": False})
            w["chat_all"] = w["chat_all"] or ch.get("chat_all", False)
    for cid in list(monitors):
        if cid not in wanted:
            monitors.pop(cid).stop()
    for cid, w in wanted.items():
        if cid not in monitors:
            monitors[cid] = ChatMonitor(cid, w["url"], on_message)
        monitors[cid].chat_all = w["chat_all"]


async def fan_out(cid: str, text: str, ts: float, staff: bool = True) -> None:
    from engine import process_signal
    async for s in db.settings.find({"yt_channels.id": cid}, {"_id": 1}):
        asyncio.create_task(process_signal(s["_id"], text, cid, captured_at=ts, extra={"staff": staff}))


def state(cid: str) -> dict:
    m = monitors.get(cid)
    if not m:
        return {"live": False, "video_id": None, "error": None, "checked_at": None, "messages": 0}
    return m.state
