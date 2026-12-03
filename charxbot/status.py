"""캐릭터가 답변에 넣는 상태창(`[( 이름 | Location: … | Energy: 75% … )] [ Time | 2024-05-20 … )]`)을 찾아 디스코드 임베드로 바꾼다.

카드마다 형식이 조금씩 달라서 엄격한 규격 대신 느슨하게 읽는다:
- `[` … `]` 안에 `|`로 나뉜 항목이 3개 이상이고 안에 대괄호가 없으면 상태창으로 본다. 여는 `(`와 닫는 `)`는 있어도 없어도 된다.
- 항목 종류: `#RRGGBB`(임베드 색), `키: 값`(필드), `키: 75%`(막대로 표시하는 수치), `🌸:'대사'`(키가 이모지뿐이면 인용문),
  콜론이 없는 항목(첫 항목은 제목, 나머지는 한 줄 설명. `Time | 날짜 | 시각 | 날씨` 같은 블록은 임베드 아래 줄에 붙는다).
화면에만 바꿔서 보여 주고, 모델이 쓴 원문은 대화 기억에 그대로 남긴다(다음 답변이 같은 형식을 이어가도록).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import discord

MAX_PANELS = 3
MAX_BODY = 1500
_BLOCK = re.compile(r"\[\s*\(?([^\[\]]{3,%d}?)\)?\s*\]" % MAX_BODY)
_COLOR = re.compile(r"#([0-9a-fA-F]{6})")
_KV = re.compile(r"([^:：|]{1,30}?)\s*[:：]\s*(.+)", re.S)
_PERCENT = re.compile(r"(\d{1,3})\s*%")
_EMOJI_KEY = re.compile(r"[^\w\s]{1,4}")
_TIME_WORDS = {"time", "시간", "날짜", "date"}
BAR_CELLS = 10
INLINE_MAX = 26


@dataclass
class Panel:
    title: str = ""
    color: int | None = None
    quote: str = ""
    fields: list[tuple[str, str]] = field(default_factory=list)
    stats: list[tuple[str, int]] = field(default_factory=list)
    plain: list[str] = field(default_factory=list)

    @property
    def is_main(self) -> bool:
        return bool(self.fields or self.stats or self.quote)


def parse_panel(body: str) -> Panel | None:
    """`|`로 나뉜 항목들을 Panel로. 상태창으로 보기 어려우면 None."""
    parts = [p.strip() for p in body.split("|")]
    if len(parts) < 3 or any(not p for p in parts):
        return None
    panel = Panel()
    for i, part in enumerate(parts):
        color = _COLOR.fullmatch(part)
        if color:
            panel.color = int(color.group(1), 16)
            continue
        kv = _KV.fullmatch(part)
        if kv and not kv.group(1).strip().isdigit():  # `20:10 PM` 같은 시각은 키: 값이 아니다
            key, value = kv.group(1).strip(), kv.group(2).strip()
            pct = _PERCENT.fullmatch(value)
            if _EMOJI_KEY.fullmatch(key):
                panel.quote = value.strip("'\"“”‘’ ")
            elif pct:
                panel.stats.append((key, min(int(pct.group(1)), 100)))
            else:
                panel.fields.append((key, value))
        elif i == 0:
            panel.title = part
        else:
            panel.plain.append(part)
    return panel if (panel.is_main or panel.plain) else None


def extract_status(text: str) -> tuple[str, list[discord.Embed]]:
    """답변에서 상태창을 떼어 (남은 본문, 임베드 목록)으로 돌려준다. 상태창이 없으면 (원문, [])."""
    panels: list[Panel] = []

    def take(m: re.Match) -> str:
        panel = parse_panel(m.group(1))
        if panel is None:
            return m.group(0)
        panels.append(panel)
        return ""

    rest = _BLOCK.sub(take, text)
    if not panels:
        return text, []
    rest = re.sub(r"[ \t]+\n", "\n", rest)
    rest = re.sub(r"\n{3,}", "\n\n", rest).strip()
    return rest, build_embeds(panels)


def bar(percent: int) -> str:
    filled = int(percent / 100 * BAR_CELLS + 0.5)  # 반올림(파이썬 round는 .5를 짝수 쪽으로 보낸다)
    return "█" * filled + "░" * (BAR_CELLS - filled)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _footer(panel: Panel) -> str:
    items = list(panel.plain)
    if panel.title and panel.title.lower() not in _TIME_WORDS:
        items.insert(0, panel.title)
    return " · ".join(items)


def build_embeds(panels: list[Panel]) -> list[discord.Embed]:
    """수치·필드가 있는 상태창마다 임베드를 만들고, 날짜·시각·날씨처럼 설명뿐인 블록은 첫 임베드 아래 줄로 붙인다."""
    mains = [p for p in panels if p.is_main][:MAX_PANELS]
    notes = [_footer(p) for p in panels if not p.is_main and p.plain]
    if not mains:  # 설명뿐인 블록만 있으면 그것을 임베드 하나로
        only = panels[0]
        return [discord.Embed(title=_cut(only.title, 256) or None, description=_cut(" · ".join(only.plain), 4000))]
    embeds = []
    for panel in mains:
        embed = discord.Embed(title=_cut(panel.title, 256) or None,
                              description=_cut(f"*“{panel.quote}”*", 4000) if panel.quote else None)
        if panel.color is not None:
            embed.color = panel.color
        for key, value in panel.fields[:12]:
            embed.add_field(name=_cut(key, 256), value=_cut(value, 1024), inline=len(value) <= INLINE_MAX)  # 짧은 값은 한 줄에 2~3개씩 나란히(세로로 길어지는 걸 줄인다)
        if panel.stats:
            lines = [f"`{_cut(k, 12):<10}` {bar(n)} **{n}%**" for k, n in panel.stats[:12]]
            embed.add_field(name="수치", value=_cut("\n".join(lines), 1024), inline=False)
        embeds.append(embed)
    foot = " · ".join(n for n in [*notes, *(_footer(p) for p in mains if p.plain)] if n)
    if foot:
        embeds[0].set_footer(text=_cut(foot, 2048))
    return embeds
