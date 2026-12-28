"""Static guard: the inspection route must never issue Telegram writes or join channels."""
from pathlib import Path


def test_inspection_only_reads_telegram():
    source = (Path(__file__).parents[1] / "tg_inspect.py").read_text()
    for forbidden in ("JoinChannelRequest", "send_message(", "edit_message(", "delete_messages(",
                      "download_media(", "send_file(", "UploadMediaRequest"):
        assert forbidden not in source
