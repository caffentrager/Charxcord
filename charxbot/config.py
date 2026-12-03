"""환경변수 설정. 의존성 없이 .env를 읽고, 값은 Settings 한 곳에 모은다."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

ROOT = Path(__file__).resolve().parent.parent
BACKEND_LABELS = {"claude-cli": "Claude (CLI 브리지)", "codex-cli": "Codex·ChatGPT (CLI 브리지)"}


def load_env(path: Path) -> None:
    """.env를 읽는다. 이미 설정된 환경변수는 덮어쓰지 않는다."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _ids(raw: str) -> frozenset[int]:
    return frozenset(int(x) for x in raw.split(",") if x.strip().isdigit())


@dataclass(frozen=True)
class Settings:
    token: str = ""
    # --- 모델 서버 ---
    llm_url: str = "http://127.0.0.1:8081/v1/chat/completions"
    llm_model: str = "gemma-4-e4b"
    max_tokens: int = 2048
    temperature: float = 1.0
    top_p: float = 0.95
    top_k: int = 64
    # --- CLI 브리지(Claude·Codex 구독을 OpenAI 호환 API로 감싼 로컬 서버, E:\llama\cli-openai-bridge). 비워 두면 로컬 모델만 쓴다 ---
    bridge_url: str = ""               # 예: http://127.0.0.1:8765/v1/chat/completions
    bridge_key: str = ""               # 브리지의 CLI_BRIDGE_API_KEY와 같은 값(코덱스를 켜면 필수). 로그·화면에 찍지 않는다
    bridge_models: tuple[str, ...] = ("claude-cli", "codex-cli")
    # --- 컨텍스트 보호 (글자 수 기준) ---
    history_turns: int = 10            # 모델에게 보내는 최근 주고받은 횟수(글자 수 예산과 함께 제한)
    history_keep_turns: int = 500      # 채널당 저장해 두는 주고받은 횟수(내보내기용. 모델에게 보내는 양과는 별개)
    max_input_chars: int = 1500        # 한 메시지에서 모델에 넘기는 최대 글자 수
    history_char_budget: int = 6000    # 대화 기억으로 함께 보내는 최대 글자 수
    persona_char_budget: int = 10000   # 캐릭터 카드(설명·성격·상황·예시)에 쓰는 최대 글자 수
    lore_char_budget: int = 10000      # 로어북에서 끌어오는 최대 글자 수
    lore_scan_messages: int = 4        # 로어북 키워드를 찾을 최근 메시지 수
    # --- 답변 나눠 보내기 ---
    streaming: bool = True             # 답변을 만드는 동안 글이 실시간으로 보이게(채널별로 /캐릭터 스트리밍에서 바꿈)
    stream_interval: float = 1.2       # 실시간 메시지를 고치는 간격(초). 디스코드 요청 제한을 지키려고 너무 줄이지 않는다
    split_reply: bool = True
    status_embed: bool = True          # 답변 속 상태창([( 이름 | 키: 값 … )])을 임베드로 보여 줄지
    split_max_messages: int = 3
    split_delay_per_char: float = 0.04
    split_delay_max: float = 2.0
    split_max_total_chars: int = 400
    # --- charx 업로드 ---
    main_channel_ids: frozenset[int] = frozenset()
    max_charx_bytes: int = 20 * 1024 * 1024
    realm_max_bytes: int = 100 * 1024 * 1024  # RisuRealm에서 받아오는 카드의 크기 제한(디스코드 첨부 제한과 별개)
    max_channels_per_guild: int = 30
    upload_cooldown: float = 60.0      # 같은 사람이 연달아 올릴 수 있는 간격(초)
    # --- 다수대화(캐릭터끼리 대화) ---
    duo_main_channel_ids: frozenset[int] = frozenset()
    duo_turns: int = 10                # 한 번 시작·계속할 때 오가는 말 수
    duo_delay: float = 4.0             # 말과 말 사이 간격(초). 사람이 읽고 끼어들 틈
    duo_max_tokens: int = 500          # 한 번 말할 때 최대 토큰(대화가 길어지는 걸 막는다)
    duo_max_running: int = 2           # 동시에 진행할 수 있는 대화 수(모델 서버 보호)
    # --- 기타 ---
    main_prompt_file: Path = ROOT / "main_prompt.md"  # 모든 캐릭터에 공통으로 앞에 붙는 문체·규칙 지시(없으면 기본 지시)
    lore_position: str = "end"         # 로어북 위치: end=대화 끝 system 메시지(Risu 방식), system=맨 앞 system에 합침
    llm_log: bool = False              # 모델 서버에 보낸 요청·응답을 data/llm_log/에 기록(비교·디버깅용)
    inject_time: bool = False          # 현재 날짜·시간대를 프롬프트에 넣을지(롤플레이 몰입을 해칠 수 있어 기본 꺼짐)
    data_dir: Path = ROOT / "data"

    def backends(self) -> dict[str, dict]:
        """채널에서 고를 수 있는 모델 경로. 'local'은 항상 있고, 브리지 주소가 있으면 브리지의 모델들이 더해진다."""
        out = {"local": {"label": f"로컬 ({self.llm_model})", "url": self.llm_url, "model": self.llm_model, "key": ""}}
        if self.bridge_url:
            for model in self.bridge_models:
                out[model] = {"label": BACKEND_LABELS.get(model, model), "url": self.bridge_url, "model": model,
                              "key": self.bridge_key}
        return out

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        e = os.environ if env is None else env
        d = cls()

        def num(key: str, default, cast):
            return cast(e[key]) if e.get(key, "").strip() else default

        return cls(
            token=e.get("DISCORD_TOKEN", ""),
            llm_url=e.get("LLM_URL") or d.llm_url,
            llm_model=e.get("LLM_MODEL") or d.llm_model,
            bridge_url=(e.get("BRIDGE_URL") or "").strip(),
            bridge_key=(e.get("BRIDGE_API_KEY") or "").strip(),
            bridge_models=tuple(m.strip() for m in (e.get("BRIDGE_MODELS") or "").split(",") if m.strip()) or d.bridge_models,
            max_tokens=num("MAX_TOKENS", d.max_tokens, int),
            temperature=num("TEMPERATURE", d.temperature, float),
            top_p=num("TOP_P", d.top_p, float),
            top_k=num("TOP_K", d.top_k, int),
            history_turns=num("HISTORY_TURNS", d.history_turns, int),
            history_keep_turns=num("HISTORY_KEEP_TURNS", d.history_keep_turns, int),
            max_input_chars=num("MAX_INPUT_CHARS", d.max_input_chars, int),
            history_char_budget=num("HISTORY_CHAR_BUDGET", d.history_char_budget, int),
            persona_char_budget=num("PERSONA_CHAR_BUDGET", d.persona_char_budget, int),
            lore_char_budget=num("LORE_CHAR_BUDGET", d.lore_char_budget, int),
            lore_scan_messages=num("LORE_SCAN_MESSAGES", d.lore_scan_messages, int),
            streaming=e.get("STREAMING", "1") != "0",
            stream_interval=num("STREAM_INTERVAL", d.stream_interval, float),
            split_reply=e.get("SPLIT_REPLY", "1") != "0",
            status_embed=e.get("STATUS_EMBED", "1") != "0",
            split_max_messages=num("SPLIT_MAX_MESSAGES", d.split_max_messages, int),
            split_delay_per_char=num("SPLIT_DELAY_PER_CHAR", d.split_delay_per_char, float),
            split_delay_max=num("SPLIT_DELAY_MAX", d.split_delay_max, float),
            split_max_total_chars=num("SPLIT_MAX_TOTAL_CHARS", d.split_max_total_chars, int),
            main_channel_ids=_ids(e.get("MAIN_CHANNEL_IDS", "")),
            max_charx_bytes=num("MAX_CHARX_BYTES", d.max_charx_bytes, int),
            realm_max_bytes=num("REALM_MAX_BYTES", d.realm_max_bytes, int),
            max_channels_per_guild=num("MAX_CHANNELS_PER_GUILD", d.max_channels_per_guild, int),
            upload_cooldown=num("UPLOAD_COOLDOWN", d.upload_cooldown, float),
            duo_main_channel_ids=_ids(e.get("DUO_MAIN_CHANNEL_IDS", "")),
            duo_turns=num("DUO_TURNS", d.duo_turns, int),
            duo_delay=num("DUO_DELAY", d.duo_delay, float),
            duo_max_tokens=num("DUO_MAX_TOKENS", d.duo_max_tokens, int),
            duo_max_running=num("DUO_MAX_RUNNING", d.duo_max_running, int),
            main_prompt_file=Path(e["MAIN_PROMPT_FILE"]) if e.get("MAIN_PROMPT_FILE") else d.main_prompt_file,
            lore_position="system" if e.get("LORE_POSITION", "end").strip().lower() == "system" else "end",
            llm_log=e.get("LLM_LOG", "0") == "1",
            inject_time=e.get("INJECT_TIME", "0") == "1",
            data_dir=Path(e["DATA_DIR"]) if e.get("DATA_DIR") else d.data_dir,
        )
