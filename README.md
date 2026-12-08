# 한통 로컬 개발 환경

## 첫 실행

저장소 루트에서 PowerShell로 실행한다.

- `docker desktop status`로 Docker Desktop이 실행 중인지 확인한다.
- `docker version --format '{{.Server.Version}}'`에 엔진 버전이 출력되는지 확인한다.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose up -d --wait db
docker compose run --rm --build app alembic upgrade head
docker compose run --rm app python -m seed
docker compose run --rm app pytest -q
docker compose up -d --wait app
curl.exe -f http://127.0.0.1:8000/health
```

`/health`의 정상 응답은 `{"status":"ok"}`다. 기본 포트 8000이 사용 중이면 `.env`의 `APP_PORT`를 바꾸고 변경한 포트로 확인한다. Compose의 기본 DB 설정은 로컬 개발용이다. 다른 DB를 쓸 때는 `DATABASE_URL`에 연결 문자열을 지정한다.

## 작업 키트 CSV 불러오기

`notices.csv`, `tickets.csv`, `personas.csv` 등이 들어 있는 폴더의 경로만 지정한다. CSV 파일은 원래 이름과 UTF-8 형식으로 둔다. 키트에서 일부 파일만 받은 경우에도 해당 폴더의 파일을 읽을 수 있다.

```powershell
$kit = (Resolve-Path 'C:\경로\데이터작업키트\data').Path
docker compose run --rm --volume "${kit}:/seed-input:ro" app python -m seed --data-dir /seed-input
```

공지와 접수는 DB에 추가한다. 기존 접수번호와 동일한 데이터, 동·제목·등록 시각이 같은 공지는 재실행 시 생략한다. 접수 CSV가 가리키는 가상 세대가 없으면 함께 만든다. 페르소나·시나리오·STT 오입력 등 테스트 파일은 읽고 행 수를 출력하며, 가상 테스트 자료의 `reviewed` 값은 원문 그대로 읽는다.

## 텍스트 통화

고정 누수 접수 시나리오는 규칙 기반 어댑터로 실행할 수 있다. 각 실행은 가상 단지에 새 통화를 만들고, 마지막 줄에 DB 저장 상태를 출력한다.

```powershell
docker compose run --rm --build -e LLM_PROVIDER=rule app python -m app.voice.text_simulator --demo
docker compose run --rm -e LLM_PROVIDER=rule app pytest -q
```

직접 입력할 때는 `--demo`를 빼고 실행한다. `/종료`를 입력하거나 입력을 끝내면 통화가 종료된다. 동의 전 진행 중이던 접수는 `NEEDS_INFO`로 남는다.

기본값은 `LLM_PROVIDER=rule`이다. 로컬 음성 시연의 서버 LLM은 OpenAI `gpt-6-luna`를 사용한다. 저장소 루트의 `.env`에 `LLM_API_KEY`를 넣고 `LLM_PROVIDER=openai`, `LLM_MODEL=gpt-6-luna`, `LLM_REASONING_EFFORT=none`을 설정한다. `docker compose up -d --wait app`으로 설정을 적용한다. API에는 현재 발화·슬롯과 최근 최대 4턴이 전송되므로 시뮬레이터에는 가상 데이터만 입력한다.

## 브라우저 음성 통화

```powershell
docker compose run --rm -T --build app alembic upgrade head
docker compose run --rm -T app python -m app.voice.prepare_audio
docker compose up -d --build --wait app
Start-Process 'http://localhost:8000/call'
```

101동 1203호 가상 통화다. **전화 걸기**를 누르고 마이크를 허용한 뒤 한통의 인사가 끝나면 말한다. 고정 안내와 위험 문구는 사전 합성한 F1 음성을 쓴다. 가변 응답은 문장별로 합성하고 먼저 준비된 오디오부터 보낸다. 모델과 고정 음성은 Docker의 `voice_models` 볼륨에 보관한다.

`BROWSER_STT=deepgram`과 `DEEPGRAM_API_KEY`를 설정하면 브라우저 PCM을 Nova-3로 스트리밍한다. `auto`는 키가 있으면 Deepgram을 선택하고 키가 비어 있으면 로컬 Whisper를 사용한다. `BROWSER_ENDPOINTING_MS`는 기본 900ms다. 브라우저는 발화 뒤 이 기준보다 350ms 더 긴 무음을 감지하면 제공사에 최종 인식을 요청한다. TTS는 CPU에서 Supertonic 3 F1을 속도 0.90으로 합성한다.

**턴별 응답 지연**에는 말 끝부터 안내의 첫 소리까지와 본답 첫 소리까지를 따로 표시한다. STT는 말 끝부터 최종 인식 수신까지, 상태기계/LLM은 최종 인식부터 검증된 응답까지, TTS 첫 바이트는 본답 첫 문장의 캐시 조회 또는 합성 후 전송까지를 기록한다. 말 끝은 브라우저가 마이크 신호로 추정한다. 응답별로 적용한 `endpointing_ms`와 구간별 시간은 `call_turn`에 남는다.

실제 마이크에서는 첫 통화의 첫 말을 “물이 새요”로 시작해 위치 응답, 전기 설비 응답, “아니요, 욕실 말고 주방이에요”, “네, 맞아요”, “이만 끊을게요”까지 6턴을 읽는다. 새 통화에서 “물 새요”도 말해 첫 위치 질문이 나오는지 확인한다. 특히 위치와 시작 시점 사이에 잠깐 쉬어 한 응답으로 처리하는지 확인한다.

| 설정 | 용도 |
| --- | --- |
| `LLM_API_KEY` | OpenAI 프로젝트 API 키. Luna 요청에 사용한다. |
| `DEEPGRAM_API_KEY` | Nova-3 한국어 브라우저 음성 인식에 사용하는 Deepgram 프로젝트 키. 로컬 Whisper 선택 시 비워 둔다. |
| `PUBLIC_BASE_URL`, `TUNNEL_TOKEN` | 추후 Twilio 연결에 사용할 고정 HTTPS 주소와 Cloudflare Tunnel 커넥터 토큰. 토큰은 커넥터에만 제공한다. |
| `PHONE_ACCOUNT_SID`, `PHONE_AUTH_TOKEN`, `PHONE_NUMBER` | 추후 Twilio 계정 식별자, 인증 토큰, 발신번호. |

전화 게이트웨이와 터널 설정은 Twilio 연동 단계에서 사용한다. 키와 토큰은 서버의 `.env`에 보관한다.

## 위험 인계와 개인정보 거절

```powershell
docker compose run --rm -e LLM_PROVIDER=rule app python -m app.voice.text_simulator --guard-demo hazard
docker compose run --rm -e LLM_PROVIDER=rule app python -m app.voice.text_simulator --guard-demo privacy
```

위험 표현은 원문에서 먼저 검사한다. 안전 안내 후 관리사무소 연결을 안내하고, `call_turn`에 `handoff` 이벤트를 남긴다. 채널은 응답을 보낸 뒤 저장된 인계 이벤트를 받는다. 텍스트 모드에서는 전화 연결이나 문자를 보내지 않는다. 위험 접수는 `ticket.urgent`와 `ticket.hazard_type`에 저장된다. 기존 로컬 DB는 `docker compose run --rm app alembic upgrade head`로 갱신한다.

다른 세대 정보는 조회 없이 거절하고 민감 번호는 기록 전에 가린다. 안전 문구는 시연용이다. [한국가스안전공사](https://www.kgs.or.kr/kgs/abad/view.do) · [국민안전24 전기·가스](https://www.safekorea.go.kr/safekorea-kor/acts/nacts/action-guide.do?category=electircGasAccident&menuSn=4) · [국민안전24 화재](https://www.safekorea.go.kr/safekorea-kor/acts/nacts/action-guide.do?category=fires&menuSn=4)

## 담당자 화면

`.env`에 로컬 담당자 비밀번호 `STAFF_PASSWORD`를 지정하고 아래 명령을 실행한다. 로컬 HTTP에서는 `STAFF_COOKIE_SECURE=0`을 사용한다.

```powershell
docker compose up -d --build --wait app
Start-Process 'http://127.0.0.1:8000/staff/tickets'
```

- 접수 목록은 긴급, 확인 필요, 접수, 방문 예정, 처리 완료 순으로 보여 준다. 같은 우선순위에서는 처리 기한이 가까운 건을 먼저 보여 준다.
- 접수 상세에서 한국 시간으로 방문 날짜와 시간을 저장하면 상태가 `SCHEDULED`로 바뀌고 `ticket.visit_at`에 일정이 남는다. 재전화 조회에서 읽을 일정 필드다.
- 공지 관리에서 가상 단지 공지를 등록하거나 수정한다. 변경된 공지와 갱신 시각은 DB에 바로 저장된다.
- 긴급 접수에는 접수 후 경과 분과 인계 상태를 표시한다. 상세에서는 위험 유형과 가상 연락처를 확인할 수 있다. `전화하기`는 기기의 전화 앱을 여는 링크다.

## 재전화와 공지 안내

```powershell
docker compose run --rm -T -e LLM_PROVIDER=rule app python -m app.voice.text_simulator --lookup-demo
```

시뮬레이터의 기본 가상 발신번호는 101동 1203호의 `010-0000-1203`이다. 촬영 대본의 주방 누수 일정을 듣고 싶으면 먼저 `--demo`로 접수하고, 담당자 상세에서 12월 12일 14:00으로 저장한다. 공지에는 갱신 시각을 한국 시간으로 읽어 주고, 해당 공지가 없거나 `.env`의 `NOTICE_STALE_HOURS`(기본 24시간)를 넘기면 관리사무소 연결을 제안한다. 입주민이 동의하면 연결 요청을 기록한다.

## 촬영용 접수 초기화

촬영 중 만든 접수를 지우고 기본 CSV의 접수 상태와 방문 일정으로 돌아갈 때 실행한다.

```powershell
docker compose run --rm -T app python -m seed --reset-demo-tickets
```

가상 단지의 종료된 시뮬레이터·테스트 통화와 해당 접수, 대화 기록, 문자 로그를 삭제한다. 기본 시드 접수의 상태와 일정은 `tickets.csv` 값으로 복원한다. 현재 공지, 진행 중인 통화, 다른 채널 접수는 보존한다. 외부 작업 키트를 썼다면 같은 `--data-dir`을 함께 지정한다.

## 기준 문서 동기화

원본을 수정한 뒤 저장소 루트에서 실행한다. `docs/`의 네 기준 문서를 상위 `SVC_Seoul_AI` 폴더의 원본으로 덮어쓴다.

```powershell
.\scripts\sync-docs.ps1
```
