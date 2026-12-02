"""시험용 charx 파일을 만든다: python tools/make_sample_charx.py [출력경로]

디스코드 메인 채널에 끌어다 놓아서 흐름을 확인하는 용도다. 실제 카드 형식(card.json, Character Card V3)을 따른다.
"""
import json
import struct
import sys
import zipfile
import zlib
from pathlib import Path


def tiny_png(rgb=(120, 90, 200), size=64) -> bytes:
    """외부 라이브러리 없이 단색 PNG를 만든다."""
    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    row = b"\x00" + bytes(rgb) * size
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * size)) + chunk(b"IEND", b""))


CARD = {
    "spec": "chara_card_v3",
    "spec_version": "3.0",
    "data": {
        "name": "시험용 마녀 리제",
        "description": "{{char}}는 숲속 오두막에 사는 마녀다. 약초와 차에 밝고, 말투는 느긋하며 장난기가 있다. "
                       "{{user}}가 찾아오면 차를 내어 준다.",
        "personality": "느긋함, 장난기, 호기심",
        "scenario": "비 오는 저녁, 숲속 오두막의 난롯가.",
        "first_mes": "어머, 비를 맞았구나, {{user}}. 들어와서 차 한 잔 하렴. 난로 옆이 따뜻해.",
        "mes_example": "<START>\n{{user}}: 안녕하세요.\n{{char}}: 어서 와. 오늘은 카모마일이 잘 우려졌단다.",
        "system_prompt": "",
        "post_history_instructions": "",
        "alternate_greetings": [],
        "creator": "sample",
        "tags": ["sample"],
        "assets": [{"type": "icon", "uri": "embeded://assets/icon/images/main.png", "name": "main", "ext": "png"}],
        "character_book": {"entries": [
            {"keys": ["오두막"], "content": "오두막 지붕에는 이끼가 두껍게 자라 있고, 처마 밑에 말린 약초가 걸려 있다.",
             "enabled": True, "insertion_order": 1},
            {"keys": ["고양이"], "content": "{{char}}는 '먹물'이라는 검은 고양이를 키운다.", "enabled": True, "insertion_order": 2},
        ]},
    },
}

if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "sample.charx")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("card.json", json.dumps(CARD, ensure_ascii=False))
        z.writestr("assets/icon/images/main.png", tiny_png())
    print(f"만들었어요: {out.resolve()}")
