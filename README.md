# charx Discord Bot

로컬 llama.cpp(`llama-server`)의 OpenAI 호환 API를 쓰는 디스코드 캐릭터 챗봇입니다.
**메인 채널에 `.charx` 파일을 올리면**, 카드에 적힌 캐릭터 이름으로 새 채널을 만들고 그 채널에서 캐릭터와 대화합니다.

## 동작
1. 메인 채널에 `.charx` 파일을 올립니다.
2. 봇이 카드(`card.json`)를 읽고 캐릭터 이름으로 텍스트 채널을 만듭니다 (메인 채널과 같은 카테고리).
3. 새 채널에 카드의 첫 인사(`first_mes`)를 올립니다. `{{user}}`는 파일을 올린 사람의 이름으로 바뀝니다. `first_mes`가 없으면 모델이 짧은 첫 장면을 씁니다. 카드에 대표 이미지가 있으면 첫 인사에 붙입니다.
4. 그 채널에서는 멘션 없이 모든 메시지에 캐릭터가 답합니다. 대화 기억은 `data/`에 저장되어 재시작해도 이어집니다.

## 지원하는 카드 내용
[Character Card V3 규격](https://github.com/kwaroran/character-card-spec-v3/blob/main/SPEC_V3.md)의 CharX(zip, 루트의 `card.json`)를 읽습니다.

| 카드 필드 | 쓰임 |
|---|---|
| `system_prompt` | 공통 프롬프트(아래)를 대체. `{{original}}`을 쓰면 공통 프롬프트를 그 자리에 넣음 |
| `description`, `personality`, `scenario`, `mes_example` | 시스템 프롬프트에 넣음 (글자 수 예산을 넘으면 예시 대화부터 뺌) |
| `first_mes` | 채널을 열 때 올리는 첫 인사 |
| `post_history_instructions` | 매번 마지막 사용자 메시지 뒤에 붙임 |
| `character_book` (로어북) | `constant` 항목은 항상, 나머지는 최근 대화에 키워드가 나올 때 넣음. `selective`, `secondary_keys`, `case_sensitive` 지원. 카드의 `scan_depth`(스캔할 메시지 수), `token_budget`, `recursive_scanning`을 따르며, 예산이 모자라면 `insertion_order`가 높은 항목부터 채움(Risu와 같은 규칙). Risu의 이미지 태그 규칙 항목은 제외하고 `@@` 지시어 줄은 지움 |
| `assets`의 `main` 아이콘 | 첫 인사에 이미지로 첨부 (`embeded://`, `data:` URL, `assets/icon/` 폴더) |
| `{{char}}`, `{{user}}`, `<BOT>`, `<USER>`, `{{// 주석}}` | 치환·제거 |

로어북은 맨 앞 system이 아니라 **대화 끝의 system 메시지**로 보냅니다(`LORE_POSITION=end`, 기본). Risu의 `@@depth 0`과 같은 위치이고, 맨 앞에 묻어 두면 모델이 훨씬 덜 씁니다. 채팅 템플릿이 중간 system을 거부하면 `LORE_POSITION=system`으로 바꾸세요.

## 공통 프롬프트와 길이
- 프로젝트 폴더의 `main_prompt.md`가 모든 캐릭터 앞에 붙는 문체·규칙 지시입니다(매 메시지마다 읽어서 봇을 끄지 않고 고칠 수 있음, `{{user}}`/`{{char}}` 사용 가능). 개인 프리셋이라 저장소에서 제외됩니다. 없으면 짧은 기본 지시를 씁니다.
- 이 봇의 답변 품질은 [Risu(RisuAI)](https://github.com/kwaroran/RisuAI)의 메인 프롬프트를 쓸 때와 맞춰서 개발·검증했습니다. 다만 그 문구는 Risu 소스(GPL-3.0, © 2024 Kwaroran)에 들어 있는 글이라 **이 저장소에는 포함하지 않습니다.** 쓰고 싶다면 Risu의 프롬프트 설정에서 직접 복사해 `main_prompt.md`로 저장하고, Risu의 `<user>` 표기는 `{{user}}`로 바꾸세요. 직접 쓴 지시를 넣어도 됩니다.
- 응답 길이(`MAX_TOKENS`)는 카드가 아니라 설정 값입니다(기본 2048). 카드에 들어 있는 건 로어북 설정뿐입니다.
- 채널을 만든 사람의 말은 표시 없이 그대로 보내고, 다른 사람의 말에만 `(말하는 사람: 이름)`을 붙입니다. 다른 사람이 말하기 시작하면 그때부터 화자 표시 안내가 프롬프트에 들어갑니다.

## 요청·응답 기록 (비교·디버깅)
`.env`에 `LLM_LOG=1`을 쓰면 모델 서버에 **실제로 보낸 요청(JSON 그대로)과 받은 응답**을 `data/llm_log/`에 남깁니다.
`last.txt`는 가장 최근 1건을 읽기 좋게 푼 것이고, 날짜별 `.jsonl`에는 전부 쌓입니다. 다른 프런트엔드(Risu 등)의 요청과 나란히 놓고 비교할 때 쓰세요. 대화 내용이 담기므로 `data/`와 함께 저장소에서 제외됩니다.

**지원하지 않는 것:** Risu 전용 기능(`module.risum`의 스크립트·트리거), 대체 인사 선택, 감정 스프라이트·배경 같은 다른 에셋.
로어북의 정규식 키(`use_regex`)는 외부에서 올린 파일이라 실행하지 않습니다. `용|드래곤`처럼 `|`로만 나눈 단순한 키만 글자 그대로 풀어 씁니다.

## 준비
1. Python 3.10 이상, 실행 중인 `llama-server` (`/v1/chat/completions` 지원)
2. [Discord 개발자 포털](https://discord.com/developers/applications)에서 봇을 만들고 **Message Content Intent**를 켭니다.
3. 봇 초대: scope `bot`, `applications.commands`, 권한은 **채널 관리, 채널 보기, 메시지 보내기, 메시지 기록 보기, 파일 첨부** (권한 정수 `101392`).
4. 설치와 설정
   ```
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   copy .env.example .env      # DISCORD_TOKEN 등을 채웁니다
   ```
5. 실행: `run_bot.bat` 또는 `.venv\Scripts\python.exe -m charxbot`
6. 메인 채널로 쓸 채널에서 `/메인채널 설정`을 실행합니다 (또는 `.env`의 `MAIN_CHANNEL_IDS`).

`.env`에는 봇 토큰이 들어가므로 절대 공유하거나 커밋하지 마세요.
시험용 카드는 `python tools/make_sample_charx.py`로 만들 수 있습니다.

## 슬래시 명령
| 명령 | 설명 |
|---|---|
| `/메인채널 설정·해제·목록` | charx를 올릴 채널 관리 (채널 관리 권한) |
| `/캐릭터 정보` | 이 채널 캐릭터의 이름·설명·로어북 수 |
| `/캐릭터 초기화` | 대화 기억을 지우고 첫 인사부터 다시 시작 |
| `/캐릭터 삭제` | 채널과 저장된 데이터 삭제 (올린 사람 또는 채널 관리 권한) |
| `/상태` | 모델 서버와 봇 상태 |

캐릭터 채널에서 `//`로 시작하는 메시지에는 캐릭터가 답하지 않습니다 (사람끼리 이야기할 때).

## 안전장치
- 올라온 파일은 디스크에 풀지 않고 메모리에서 `card.json`과 대표 이미지만 읽습니다. 크기·항목 수 제한이 있습니다.
- 서버당 캐릭터 채널 수(`MAX_CHANNELS_PER_GUILD`)와 같은 사람의 연속 업로드(`UPLOAD_COOLDOWN`)를 제한합니다.
- 사용자 메시지에서 모델 제어 토큰을 지우고, 줄머리의 `SYSTEM:` 같은 역할 표시를 무력화합니다. 여러 사람이 말하는 채널이라 메시지 앞에 `(말하는 사람: 이름)`을 붙입니다.
- 답변의 `@everyone` 등은 핑이 가지 않습니다.
- 카드 내용은 올린 사람이 쓴 것이므로 모델 프롬프트에 그대로 들어갑니다. 신뢰할 수 있는 사람만 메인 채널에 쓸 수 있게 하세요.

## 구조
```
charxbot/
  config.py    환경변수 → Settings
  charx.py     charx(zip) 파서, Character·LoreEntry
  prompt.py    카드 → 시스템 프롬프트, 로어북 선택, 매크로
  chat.py      대화 엔진 (요청 조립, 기억 맞추기, 오류 처리, 첫 인사)
  llm.py       llama-server 호출
  debuglog.py  요청·응답 기록 (LLM_LOG=1)
  store.py     캐릭터 라이브러리, 채널 연결, 대화 기억 (data/ 아래 JSON)
  textutil.py  입력 정화, 답변 나누기, 채널 이름
  app.py       디스코드 봇 (업로드 처리, 채널 생성, 대화)
  commands.py  슬래시 명령
tests/         pytest (python -m pytest)
```

## 컨텍스트 조절
카드가 길면 모델 컨텍스트를 넘길 수 있어, 글자 수 예산으로 막습니다 (`.env.example` 참고).
`PERSONA_CHAR_BUDGET`(카드), `HISTORY_CHAR_BUDGET`(대화 기억), `LORE_CHAR_BUDGET`(로어북)의 합이 모델 컨텍스트에 들어가도록 맞추세요.
컨텍스트 초과 오류가 나면 기억을 비우고 한 번 더 시도합니다.

## 데이터와 개인정보
`data/`(캐릭터 카드, 채널 연결, 채널별 대화 기억)는 저장소에서 제외됩니다. 대화 내용이 이 폴더에 JSON으로 남으므로 공유하지 마세요.

이 프로젝트는 [gemma-discord-bot](https://github.com/caffentrager/gemma-discord-bot)의 입력 정화·답변 나누기·컨텍스트 보호 코드를 나눠서 가져왔습니다.

## 라이선스와 출처
- 이 저장소의 코드와 문서는 [MIT 라이선스](LICENSE)입니다.
- 이 저장소에는 **Risu(GPL-3.0)에서 가져온 문구를 포함하지 않습니다.** 코드는 직접 작성했고, 메인 프롬프트(`main_prompt.md`)는 `.env`처럼 각자 로컬에서 따로 준비하는 파일로 저장소 밖에 둡니다. Risu의 프롬프트를 복사해 쓴다면 그 문구는 Risu의 라이선스(GPL-3.0)를 따릅니다.
- 이 프로젝트는 Risu와 관계없는 비공식 프로젝트입니다. charx(CharX)는 [Character Card V3 규격](https://github.com/kwaroran/character-card-spec-v3)을 참고해 직접 구현한 파서로 읽습니다.
- 캐릭터 카드(`.charx`)는 이 저장소에 포함되어 있지 않습니다. 카드의 저작권은 각 제작자에게 있습니다.
