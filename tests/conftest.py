import io
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from make_sample_charx import CARD, tiny_png  # noqa: E402


def make_charx(card: dict | None = None, files: dict[str, bytes] | None = None, card_name: str = "card.json") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(card_name, json.dumps(card if card is not None else CARD, ensure_ascii=False))
        for name, data in (files if files is not None else {"assets/icon/images/main.png": tiny_png()}).items():
            z.writestr(name, data)
    return buf.getvalue()
