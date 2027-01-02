"""Voice notes have a duration, unlike ordinary documents."""
from types import SimpleNamespace as NS

from telethon.tl.types import DocumentAttributeAudio, MessageMediaDocument

from test_tg_inspect import api  # noqa: F401


def test_voice_duration_and_empty_media_size(api):
    client, manager, channel, calls, inspect = api
    audio = NS(size=296503, mime_type="audio/ogg", attributes=[DocumentAttributeAudio(duration=37, voice=True)])
    item = NS(id=18, date=None, edit_date=None, raw_text="", media=MessageMediaDocument(document=audio),
              document=audio, photo=None, grouped_id=None, views=1, forwards=0, reply_to=None, fwd_from=None, entities=[])
    result = inspect._message(item)
    assert result["media_type"] == "voice" and result["duration"] == 37 and result["file_size"] == 296503
    item.document = None
    item.media = None
    assert inspect._message(item)["file_size"] is None
