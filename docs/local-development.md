# 한통 로컬 개발 환경

[프로젝트 소개와 시연 화면](../README.md)

## 첫 실행

저장소 루트에서 PowerShell로 실행한다.

- `docker desktop status`로 Docker Desktop이 실행 중인지 확인한다.
- `docker version --format '{{.Server.Version}}'`에 엔진 버전이 출력되는지 확인한다.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
python -c "import secrets; print(secrets.token_urlsafe(36))"
```

마지막 명령을 세 번 실행해 서로 다른 값을 `.env`의 `POSTGRES_PASSWORD`, `WEB_DB_KEY`, `HOME_LINK_SECRET`에 하나씩 넣는다. 기존 값이 있으면 유지한다. 담당자 화면은 별도 `STAFF_PASSWORD`도 설정한다. 기존 볼륨의 DB 암호는 환경 파일만 바꿔도 자동 변경되지 않는다. 기본 암호를 쓰던 설치는 기존 DB에 접속해 `psql`의 `\password`로 먼저 같은 새 암호를 지정한다.

```powershell
docker compose up -d --wait db
docker compose build app
docker compose run --rm maintenance alembic upgrade head
docker compose run --rm -T maintenance python -m app.db.provision
docker compose run --rm maintenance python -m seed
docker compose run --rm maintenance pytest -q
docker compose up -d --wait app
curl.exe -f http://127.0.0.1:8000/health
```

`/health`의 정상 응답은 `{"status":"ok"}`다. 기본 포트 8000이 사용 중이면 `.env`의 `APP_PORT`를 바꾸고 변경한 포트로 확인한다.

## DB 접근 권한

웹 컨테이너에는 소유자 암호를 전달하지 않는다. 관리 명령은 `maintenance`에서만 실행한다. 버전 0009는 전용 PostgreSQL 클러스터에서 역할 생성 권한과 public 스키마의 pgcrypto를 사용한다. 외부 DB를 쓰면 같은 DB를 가리키도록 관리용 `DATABASE_URL`과 사용자명·암호 없는 `WEB_DATABASE_URL`을 설정한다. 역할 이름은 클러스터 전체에서 공유되므로 별도 테스트 클러스터를 사용한다.

- 홈은 해당 세대의 화면 표시용 열만 읽는다. 통화는 인증된 세대의 접수·예약 등을 처리하며 다른 세대의 예약에서는 시설이 마감된 시간만 확인한다. 담당자는 HANTONG-DEMO 단지의 업무 데이터에 접근한다.
- `WEB_DB_KEY`를 교체하면 관리 컨테이너에서 `python -m app.db.provision`을 다시 실행하고 웹 컨테이너를 재생성한다. `HOME_LINK_SECRET` 교체 후 앱을 재생성하면 기존 입주민 링크와 쿠키가 모두 무효화된다.
- Docker 기본 실행은 링크 유출 방지를 위해 Uvicorn 접근 로그를 끈다. 별도 프록시에서도 쿼리 문자열과 쿠키를 기록하지 않는다. 로컬 데모에는 가상 데이터만 사용한다.

## 입주민 홈 데모

위 마이그레이션과 권한 설정을 마친 뒤 데모 데이터를 준비한다. 시드가 이미 있으면 마지막 명령만 실행한다.

```powershell
docker compose build app
docker compose run --rm maintenance python -m seed
docker compose up -d --wait app
docker compose exec -T app python -m seed.home_link
```

출력된 `/home?token=…`을 `http://127.0.0.1:8000` 뒤에 붙여 연다. 이 경로는 101동 1203호의 24시간짜리 데모 문자 링크다. 실제 문자는 발송하지 않는다. 링크를 가진 사람은 해당 세대 내역을 보고 통화할 수 있으므로 외부 체험에는 가상 세대와 아래의 Cloudflare 접근 제한을 함께 사용한다. 첫 접속 후 주소창에서 토큰이 사라지고 홈과 통화는 서명된 HttpOnly 쿠키를 사용한다. 같은 브라우저와 호스트에서 홈의 털 공이나 전화 버튼을 누르면 통화 대기 화면으로 이동한다. 통화 후 홈을 새로고침하면 변경된 기기 상태가 표시된다.

## 작업 키트 CSV 불러오기

`notices.csv`, `tickets.csv`, `personas.csv` 등이 들어 있는 폴더의 경로만 지정한다. CSV 파일은 원래 이름과 UTF-8 형식으로 둔다. 키트에서 일부 파일만 받은 경우에도 해당 폴더의 파일을 읽을 수 있다.

```powershell
$kit = (Resolve-Path 'C:\경로\데이터작업키트\data').Path
docker compose run --rm --volume "${kit}:/seed-input:ro" maintenance python -m seed --data-dir /seed-input
```

공지와 접수는 DB에 추가한다. 기존 접수번호와 동일한 데이터, 동·제목·등록 시각이 같은 공지는 재실행 시 생략한다. 접수 CSV가 가리키는 가상 세대가 없으면 함께 만든다. 페르소나·시나리오·STT 오입력 등 테스트 파일은 읽고 행 수를 출력하며, 가상 테스트 자료의 `reviewed` 값은 원문 그대로 읽는다.

## 텍스트 통화

고정 누수 접수 시나리오는 규칙 기반 어댑터로 실행할 수 있다. 각 실행은 가상 단지에 새 통화를 만들고, 마지막 줄에 DB 저장 상태를 출력한다.

```powershell
docker compose build app
docker compose run --rm -e LLM_PROVIDER=rule maintenance python -m app.voice.text_simulator --demo
docker compose run --rm -e LLM_PROVIDER=rule maintenance pytest -q
```

직접 입력할 때는 `--demo`를 빼고 실행한다. `/종료`를 입력하거나 입력을 끝내면 통화가 종료된다. 동의 전 진행 중이던 접수는 `NEEDS_INFO`로 남는다.

기본값은 `LLM_PROVIDER=rule`이다. 규칙으로 해석하기 어려운 턴에 OpenAI `gpt-6-luna`를 쓰려면 저장소 루트의 `.env`에 `LLM_API_KEY`를 넣고 `LLM_PROVIDER=openai`, `LLM_MODEL=gpt-6-luna`, `LLM_REASONING_EFFORT=none`을 설정한다. `docker compose up -d --build --wait app`으로 적용한다. API에는 현재 발화·슬롯과 최근 최대 4턴이 전송되므로 시뮬레이터에는 가상 데이터만 입력한다. Luna가 필요한 턴에는 한 번 호출해 보정 문장과 상태별 의도·슬롯을 받는다. 원문을 먼저 검사하고 보정 문장도 슬롯 반영 전에 위험·개인정보 검사를 거친다.

같은 슬롯을 두 차례 물어도 확인할 수 없으면 마지막 답변을 미확인 발화로 저장할 준비를 하고 다음 슬롯을 묻는다. 최종 접수는 `NEEDS_INFO`로 저장한다. 담당자 화면의 접수 상세에서 슬롯별 원문을 볼 수 있다.

### 가상 발신번호 전화 시연

```powershell
docker compose build app
docker compose run --rm maintenance python -m seed
docker compose run --rm maintenance python -m app.voice.text_simulator --mock-phone completed --from-number 02-0000-1203 --demo
docker compose run --rm maintenance python -m app.voice.text_simulator --mock-phone completed --lookup-demo
docker compose run --rm maintenance python -m app.voice.text_simulator --mock-phone no-answer --guard-demo hazard
```

`010-0000-1203`과 `02-0000-1203`은 같은 가상 세대다. 첫 명령으로 앱을 빌드하고 시드를 적용한 뒤, 집 전화 발신 시연으로 누수를 접수한다. 이 접수의 방문 일정을 담당자 화면에서 저장한 다음 조회 시연을 실행하면 같은 접수의 일정을 안내한다. 공지 본문과 시작 시간을 수정하면 다음 조회에 반영된다. 접수·방문 문자는 모두 세대 휴대폰에 대한 모의 발송으로 표시된다.

대본 옵션 없이 실행하면 직접 발화를 입력할 수 있다. 확인 단계에서 `[1]`과 `[2]`는 터치톤 입력이다. `[인식 실패]`를 연속으로 두 번 입력하면 상담원에게 인계한다. `--mock-phone`에는 `completed`, `no-answer`, `busy`, `failed`를 지정할 수 있다. 담당자의 **통화 인계 및 연락 요청**에서 대상, 요약, 모의 연결 결과와 연락 필요 여부를 확인한다. 가상 미등록 번호의 인계는 **미등록 발신**으로 표시한다. 요약 문자 처리 결과는 `call_turn`의 `transfer_result` 이벤트에 저장된다. 가상 번호와 로컬 규칙으로 실행하며, 실제 전화망이나 문자 업체에 요청하지 않는다.

## 브라우저 음성 통화

```powershell
docker compose build app
docker compose run --rm -T maintenance alembic upgrade head
docker compose run --rm -T maintenance python -m app.db.provision
docker compose run --rm -T app python -m app.voice.prepare_audio
docker compose up -d --build --wait app
docker compose exec -T app python -m seed.home_link
```

101동 1203호 가상 통화다. **전화 걸기**를 누르고 마이크를 허용하면 바로 말할 수 있다. 첫인사나 안내 중에 말하면 음성 재생이 멈추고, 안내 전문은 화면의 대화 자막에 남는다. 고정 안내와 위험 문구는 사전 합성한 F1 음성을 쓴다. 되읽기 첫 문장은 필요한 정보가 모이면 먼저 합성하고, “확인할게요.”와 이어서 한 오디오로 재생한다. 정정으로 내용이 바뀌면 새 문장을 합성한다. 모델과 고정 음성은 Docker의 `voice_models` 볼륨에 보관한다.

`BROWSER_STT=deepgram`과 `DEEPGRAM_API_KEY`를 설정하면 브라우저 PCM을 Nova-3로 스트리밍한다. `auto`는 키가 있으면 Deepgram을 선택하고 키가 비어 있으면 로컬 Whisper를 사용한다. `BROWSER_ENDPOINTING_MS`는 기본 900ms다. 브라우저는 발화 뒤 이 기준보다 350ms 더 긴 무음을 감지하면 제공사에 최종 인식을 요청한다. “어… 그…”처럼 머뭇거리거나 “욕실인데…”처럼 문장이 덜 끝나면 650ms 더 기다린다. 그 안에 이어 말하면 두 부분을 한 턴으로 처리한다. 머뭇거리는 말만 남으면 “네, 천천히 말씀하세요.”라고 안내하고 계속 듣는다. Nova-3에서는 음성 재개를 감지하는 `SpeechStarted` 이벤트도 사용한다. [Deepgram Speech Started](https://developers.deepgram.com/docs/speech-started)

Supertonic 3 F1 기본 속도는 0.90이다. “다시 말해 주세요”, “뭐라고요?”, “못 알아들었어요”에는 직전 안내를 줄여 0.75로 다시 읽는다. 두 번째 요청부터 핵심만 읽는다. 되읽기에는 음성으로 답하거나 화면에 표시되는 **1 맞아요**와 **2 고칠게요** 버튼을 누른다. 2를 누르면 정정을 받고 새로 확인한다. 채널은 숫자 입력을 `Dtmf` 이벤트로 전달한다.

“사람이랑 통화할래요” 또는 “관리사무소 바꿔 줘”라고 말하면 바로 인계를 요청한다. 접수 중이었다면 확인된 내용을 `NEEDS_INFO`로 남긴다. 로컬 데모는 인계 안내를 재생하고 인계 이벤트를 저장한다. 전화 연결은 추후 Twilio 연동에서 처리한다.

Nova-3는 `물이 새요`, `누수`, `욕실`, `주방`, `베란다`, `천장`을 포함한 보강어를 사용한다. `물이세요`, `무리 새요`는 해석 전에 `물이 새요`로 보정하고 통화 기록에는 인식 원문을 남긴다. 되읽기 중 “욕실 말고 주방”, “아니 주방”, “주방이에요, 주방”처럼 위치가 명확한 정정은 규칙으로 처리한다. Luna가 필요한 턴은 미리 합성한 “잠깐만요.”를 호출 직전에 재생한다.

**턴별 응답 지연**에는 말 끝부터 안내의 첫 소리까지와 본답 첫 소리까지를 따로 표시한다. STT는 말 끝부터 최종 인식 수신까지, 상태기계/LLM은 최종 인식부터 검증된 응답까지, TTS 첫 바이트는 본답 첫 문장의 캐시 조회 또는 합성 후 전송까지를 기록한다. 말 끝은 브라우저가 마이크 신호로 추정한다. 각 응답의 LLM 호출 여부, 말 끝 기준과 구간별 시간은 `call_turn`에 남는다.

실제 마이크에서는 첫 통화의 첫 말을 “물이 새요”로 시작해 위치 응답, 전기 설비 응답, “아니요, 욕실 말고 주방이에요”, “네, 맞아요”까지 읽는다. “더 도와드릴 일 있으세요?” 직후에는 “없습니다”라고 답해 인사 후 자동으로 끊기는지 확인한다. 새 통화에서 “물 새요”도 말해 첫 위치 질문이 나오는지 확인한다. 특히 위치와 시작 시점 사이에 잠깐 쉬어 한 응답으로 처리하는지 확인한다.

| 설정 | 용도 |
| --- | --- |
| `LLM_API_KEY` | OpenAI 프로젝트 API 키. Luna 요청에 사용한다. |
| `DEEPGRAM_API_KEY` | Nova-3 한국어 브라우저 음성 인식에 사용하는 Deepgram 프로젝트 키. 로컬 Whisper 선택 시 비워 둔다. |
| `PUBLIC_BASE_URL` | 외부 브라우저 통화를 허용할 하나의 HTTPS 주소. 예시는 `https://hantong.example.com`이다. 비워 두면 기존 로컬 주소를 사용한다. |
| `TUNNEL_TOKEN` | Cloudflare Tunnel 커넥터 토큰. 커넥터에만 제공한다. |
| `PHONE_ACCOUNT_SID`, `PHONE_AUTH_TOKEN`, `PHONE_NUMBER` | 추후 Twilio 계정 식별자, 인증 토큰, 발신번호. |

## Cloudflare Tunnel로 브라우저 데모 공유

먼저 [첫 실행](#첫-실행)대로 가상 데이터를 넣고 한통을 실행한다. 아래 예시는 Windows에서 실행한 `cloudflared`와 기본 앱 포트 `8000`을 기준으로 한다. PC와 앱이 켜져 있는 동안 접속할 수 있다.

1. 도메인이 Cloudflare에 등록되어 있으면 대시보드의 **Networking → Tunnels**에서 터널을 만들고 **Windows**용 설치·실행 명령을 실행한다. 사용할 호스트명에 Cloudflare Access의 **Self-hosted** 앱과 체험자 이메일을 허용하는 정책을 설정한다. 터널의 **Routes → Add route → Published application**에서 같은 호스트명을 선택하고 Service URL을 `http://127.0.0.1:8000`으로 지정한다. `HTTP Host Header` 재정의는 비워 둔다. [터널 설정](https://developers.cloudflare.com/tunnel/get-started/) · [Cloudflare Access 설정](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/)
2. 도메인이 없으면 최신 `cloudflared`로 `cloudflared tunnel --url http://127.0.0.1:8000 --allowed-mail friend@example.com`을 실행한다. 실제 체험자 이메일을 넣고 출력된 `https://….trycloudflare.com`을 사용한다. `--allowed-mail`은 `cloudflared` 2026.9.2 이상에서 사용할 수 있다. 임시 주소가 바뀌면 다음 단계의 설정도 갱신한다. [Quick Tunnel 설정](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)
3. `.env`에서 `PUBLIC_BASE_URL`에 정해진 HTTPS 주소를 경로 없이 넣는다. `SMS_PROVIDER=mock`을 사용하고, 외부 담당자 화면을 사용할 때는 `STAFF_PASSWORD`와 `STAFF_COOKIE_SECURE=1`을 설정한다.

   ```powershell
   docker compose up -d --build --wait app
   docker compose exec -T app python -m seed.home_link
   ```

4. 출력된 `/home?token=…`을 공개 주소 뒤에 붙인다. 허용된 브라우저에서 링크를 열고 마이크 권한을 준 다음 브라우저 통화가 시작되는지 확인한다. 담당자 화면은 같은 주소의 `/staff/login`에서 연다.

## Workers & Pages에서 한통 배포

Workers & Pages에서 **Worker**를 만들면 `wrangler.jsonc`가 기존 Dockerfile과 Cloudflare Container를 연결한다. Worker가 HTTP와 WebSocket을 컨테이너의 `8000` 포트로 전달한다. 도메인이 없어도 `hantong-demo.<계정 서브도메인>.workers.dev`를 사용할 수 있다. Containers에는 Workers Paid 요금제와 사용량에 따른 과금이 적용된다. 이 구성은 시연 컨테이너 한 개를 사용하며 10분 동안 유휴 상태이면 해당 인스턴스가 종료된다. [Cloudflare Containers 배포](https://developers.cloudflare.com/containers/guides/deploy/) · [요금](https://developers.cloudflare.com/containers/platform/pricing/)

### 배포용 PostgreSQL 준비

가상 데이터만 넣는 별도 PostgreSQL 서버나 프로젝트를 준비한다. 접속 주소는 컨테이너에서 TLS로 접속할 수 있는 직접 연결 주소를 사용한다. DB 초기화 계정에는 데이터베이스 스키마 소유 권한, 역할 생성 권한과 `pgcrypto` 사용 권한이 필요하다. 해당 계정의 DSN은 아래 관리 작업에서만 사용한다. 예시의 호스트·데이터베이스·키는 실제 값으로 바꾼다.

```powershell
$env:DATABASE_URL = 'postgresql+psycopg://<db-owner>:<password>@<db-host>:5432/<db-name>?sslmode=verify-full&sslrootcert=system'
$env:WEB_DATABASE_URL = 'postgresql+psycopg://<db-host>:5432/<db-name>?sslmode=verify-full&sslrootcert=system'
$env:WEB_DB_KEY = '<별도로 생성한 32자 이상의 무작위 값>'
$env:HOME_LINK_SECRET = '<별도로 생성한 32자 이상의 무작위 값>'
python -m alembic upgrade head
python -m app.db.provision
python -m seed
Remove-Item Env:DATABASE_URL
```

### GitHub 연결과 런타임 설정

1. GitHub의 `ui-apply`에 `wrangler.jsonc`, `cloudflare/worker.mjs`와 최신 한통 코드가 있는 상태에서 Cloudflare **Workers & Pages → Create application → GitHub**로 저장소를 연결한다. Worker 이름은 `hantong-demo`, Production branch는 `ui-apply`, Root directory는 저장소 루트, Deploy command는 `npx --yes wrangler@4.172.1 deploy`로 설정한다. [Workers Builds 설정](https://developers.cloudflare.com/workers/ci-cd/builds/) · [컨테이너 CI 배포](https://developers.cloudflare.com/containers/guides/deploy/)
2. **Settings → Variables and Secrets**에서 런타임 아래 값을 설정한다. 처음에 값이 비어 있으면 Worker는 `503`과 설정 안내를 반환한다. [Worker 런타임 변수](https://developers.cloudflare.com/workers/ci-cd/builds/configuration/)

   | 이름 | 값 |
   | --- | --- |
   | `PUBLIC_BASE_URL` | 대시보드에 표시된 `https://hantong-demo.<계정 서브도메인>.workers.dev` |
   | `WEB_DATABASE_URL` | 위에서 설정한 사용자명과 비밀번호가 없는 DSN |
   | `WEB_DB_KEY` | DB 역할 생성 단계와 같은 값. Secret 유형으로 저장한다. |
   | `HOME_LINK_SECRET` | 데모 링크 발급에 쓸 값. Secret 유형으로 저장한다. |
   | `STAFF_PASSWORD` | 외부 관리사무소 페이지가 필요할 때 정하는 별도 비밀번호. Secret 유형으로 저장한다. |
   | `DEEPGRAM_API_KEY` | Deepgram을 사용할 때 추가하는 Secret. 기본 `BROWSER_STT=auto`는 키가 비면 로컬 Whisper를 사용한다. |

   Luna도 사용하려면 `LLM_PROVIDER=openai`, `LLM_MODEL=gpt-6-luna`, `LLM_REASONING_EFFORT=none`과 `LLM_API_KEY` Secret을 추가한다. 컨테이너는 `SMS_PROVIDER=mock`과 `STAFF_COOKIE_SECURE=1`로 실행한다. 음성 모델을 처음 받거나 컨테이너가 새로 만들어진 직후에는 통화 시작에 시간이 더 걸릴 수 있다.

3. Worker의 Cloudflare Access에서 사용할 `workers.dev` 주소를 보호하고 본인과 친구 이메일을 허용한다. 배포 주소의 `/health`가 `{"status":"ok"}`를 반환하는지 확인한다. 런타임 설정을 바꿀 때는 새 설정으로 컨테이너가 시작되도록 실행 중 인스턴스가 유휴 종료한 뒤 확인한다. [Worker에 Access 적용](https://developers.cloudflare.com/workers/configuration/cloudflare-access/)
4. 위 DB 설정이 남아 있는 로컬 PowerShell에서 `python -m seed.home_link`를 실행하고, 출력 경로를 Worker 주소 뒤에 붙인다. 같은 공개 주소의 `/staff/login`에서 방문 일정을 입력한 뒤 가상 입주민으로 재전화해 안내를 확인한다.

로컬 작업본으로 먼저 올리는 경우 Docker Desktop을 켜고 `npx.cmd --yes wrangler@4.172.1 login`과 `npx.cmd --yes wrangler@4.172.1 deploy`를 실행한다. 초기 배포 후 위 런타임 설정을 채운다. [로컬에서 배포](https://developers.cloudflare.com/containers/guides/deploy/)

## STT 오입력 CSV 평가

작업 키트의 `templates/stt_errors.csv` 예시를 평가한다. 친구 데이터가 준비되면 폴더 경로와 마지막 CSV 파일명만 바꾼다.

```powershell
$cases = (Resolve-Path -LiteralPath '..\데이터작업키트\templates').Path
docker compose run --rm -T --volume "${cases}:/stt-input:ro" app python -m app.voice.stt_csv /stt-input/stt_errors.csv
```

`--provider all`을 붙이면 같은 CSV로 규칙 단독, OpenAI 단독, 운영 모드인 규칙 우선과 OpenAI 보조를 비교한다. `--provider both`는 두 단독 모드를 비교한다. `--provider openai`와 `--provider hybrid`로 한 모드만 선택할 수 있다. OpenAI 모델을 평가하려면 API 키와 모델을 설정한다.

`stt_text`를 발신 세대가 확인되지 않은 통화의 첫 발화로 전달해 의도, 기대 슬롯, 위험 감지, 첫 행동을 각각 채점한다. 위험 확인 질문이 나온 위험 후보는 위험 감지에 포함한다. 첫 행동은 CSV의 기대값과 비교한다. 안전·개인정보 검사에서 바로 응답한 행의 의도는 제외한다. 복합 유형은 각 유형에서 세고 전체에서는 한 번만 센다. `stt_text`가 비어 있으면 미평가로 표시한다. 날짜 슬롯 비교 기준일을 바꾸려면 `--reference-date YYYY-MM-DD`를 붙인다. 평가 중 접수는 저장하지 않는다.

동·호 숫자, 위치, 정도와 증상의 같은 뜻 표현은 정규화해 비교한다. STT와 통화 맥락에서 확인할 수 없는 슬롯은 `expected_slots`에서 생략하고, 되묻기가 필요하면 `expected_action`에 `ask_clarify`를 기록한다. `{}`는 채점할 슬롯이 없는 행이다.

## 여러 턴 시나리오 CSV 평가

템플릿의 `scenarios.csv`로 PostgreSQL에 저장되는 접수 상태와 슬롯을 확인한다. 입주민 발화는 `|` 순서대로 입력하고, `[버튼1]`과 `[버튼2]`는 숫자 버튼으로 전달한다. 목록이 끝나면 통화를 종료한다.

```powershell
$kit = (Resolve-Path -LiteralPath '..\데이터작업키트\templates').Path
docker compose build app
docker compose run --rm -T --volume "${kit}:/scenario-input:ro" maintenance python -m app.voice.scenarios_csv /scenario-input/scenarios.csv --include-unreviewed --reference-date 2026-12-08
```

친구 데이터가 준비되면 `data` 폴더를 같은 위치에 마운트하고 `--include-unreviewed` 대신 `--seed-dir /scenario-input`을 쓴다. 기본 평가 대상은 `reviewed=true` 행이다. `--seed-dir`의 공지와 접수 CSV를 같은 형식으로 읽고, 기준일은 공지와 상대 날짜 채점에 사용한다. 기본은 규칙 기반이며, 기존 OpenAI 설정을 활용하려면 `--provider hybrid`를 지정한다.

검수본 126건을 시연 모델로 평가할 때는 `--provider hybrid --reference-date 2026-12-10 --reference-time 09:00`을 지정한다. 공지 주제와 조회한 접수번호는 실제 조회 기록에서, 시설·날짜·기기 등은 저장된 요청에서 채점한다. 결과에 없는 값은 불일치로 집계하고 `관찰값 없음`으로 표시한다. 모델 오류 횟수에는 시연과 같은 대체 응답으로 이어간 호출도 포함한다.

평가용 PostgreSQL 스키마는 실행마다 새로 만들고 종료 시 롤백한다. 시나리오 간 접수도 격리하고 문자는 모의 채널만 사용한다. 위험 미탐은 긍정 사례에서 통화 중 해당 유형의 위험 인계가 기록되지 않은 경우다. 오인계는 부정·안전 사례에 위험 인계가 기록된 경우다. 개인정보는 해당 시나리오에서 마스킹 전 번호나 다른 세대의 가상 전화번호·접수번호·조회 응답이 남았는지 확인한다. 대응 사례가 없는 지표는 미평가로 표시한다.

A/S 위치·증상·발생 시점·정도에는 같은 뜻의 표현을 인정한다. 설비나 시각 등 기대한 구체 정보가 없으면 일치로 세지 않는다. `정상 저장`, `정상 저장 및 필수 4항목 일치`, 전체 기대 슬롯 일치를 따로 집계하고 기존 채점 점수도 남긴다.

## 위험 인계와 개인정보 거절

```powershell
docker compose run --rm -e LLM_PROVIDER=rule maintenance python -m app.voice.text_simulator --guard-demo hazard
docker compose run --rm -e LLM_PROVIDER=rule maintenance python -m app.voice.text_simulator --guard-demo privacy
```

위험 표현은 원문에서 먼저 검사한다. 안전 안내 후 관리사무소 연결을 안내하고, `call_turn`에 `handoff` 이벤트를 남긴다. 채널은 응답을 보낸 뒤 저장된 인계 이벤트를 받는다. 텍스트 모드에서는 전화 연결이나 문자를 보내지 않는다. 위험 접수는 `ticket.urgent`와 `ticket.hazard_type`에 저장된다. 기존 로컬 DB는 `docker compose run --rm maintenance alembic upgrade head`로 갱신한다.

다른 세대 정보는 조회 없이 거절하고 민감 번호는 기록 전에 가린다. 안전 문구는 시연용이다. [한국가스안전공사](https://www.kgs.or.kr/kgs/abad/view.do) · [국민안전24 전기·가스](https://www.safekorea.go.kr/safekorea-kor/acts/nacts/action-guide.do?category=electircGasAccident&menuSn=4) · [국민안전24 화재](https://www.safekorea.go.kr/safekorea-kor/acts/nacts/action-guide.do?category=fires&menuSn=4)

## 담당자 화면

`.env`에 로컬 담당자 비밀번호 `STAFF_PASSWORD`를 지정하고 아래 명령을 실행한다. 로컬 HTTP에서는 `STAFF_COOKIE_SECURE=0`을 사용한다.

```powershell
docker compose up -d --build --wait app
Start-Process 'http://127.0.0.1:8000/staff/tickets'
```

- 접수 목록은 긴급, 확인 필요, 접수, 방문 예정, 처리 완료 순으로 보여 준다. 같은 우선순위에서는 처리 기한이 가까운 건을 먼저 보여 준다.
- 접수 상세에서 한국 시간으로 방문 날짜와 시간을 저장하면 상태가 `SCHEDULED`로 바뀌고 `ticket.visit_at`에 일정이 남는다. 재전화 조회에서 읽을 일정 필드다.
- 상세의 **보낸 문자**에는 접수 문자와 방문 일정 문구가 표시된다. 촬영용 `SMS_PROVIDER=mock`은 문자마다 **모의 발송** 상태를 남긴다.
- 공지 관리에서 가상 단지 공지를 등록하거나 수정한다. 변경된 공지와 갱신 시각은 DB에 바로 저장된다.
- **새 공지**에서 **입주민에게 알림**을 선택하면 대상 동의 문자 수신 동의 세대에 모의 문자가 기록된다. 해당 공지의 **보낸 문자**에 세대 수와 문구가 표시된다. 화면 시연용으로 101동 1203호 가상 시드 세대가 동의 상태다.
- 긴급 접수에는 접수 후 경과 분과 인계 상태를 표시한다. 상세에서는 위험 유형과 가상 연락처를 확인할 수 있다. `전화하기`는 기기의 전화 앱을 여는 링크다.

## 전화 확장 기능

가상 데이터로 전화 흐름을 시연한다. 담당자 [예약·신청 목록](http://localhost:8000/staff/requests)에서 예약과 생활 서비스, 차량 요청을 유형별로 확인할 수 있다.

| 기능 | 시연 발화 | 결과 |
| --- | --- | --- |
| 시설 예약 | “내일 오전에 헬스장 예약하고 싶어요.” | 헬스장, 독서실, 게스트하우스의 빈 시간을 확인한다. 원하는 시간에 자리가 없으면 가까운 빈 시간을 두 개까지 제안한다. 동의하면 예약과 모의 문자를 기록한다. |
| 생활 서비스 | “모레 청소 업체 연결해 주세요.” → “욕실과 창틀 청소요.” | 날짜와 요청 내용을 다시 읽고, 동의하면 담당자의 생활 서비스 탭에 기록한다. 이사와 세탁도 같은 흐름을 사용한다. |
| 가상 기기 | “거실 불 꺼 줘.” | 동의하면 발신 세대의 가상 조명 상태를 바꾼다. 보일러도 시연할 수 있다. 가스 기기 문의에는 관리사무소를 안내한다. |
| 관리비 조회 | “이번 달 관리비 얼마예요?” | 발신 세대의 이번 달 금액과 납부일만 읽는다. 개발 시드는 101동 1203호에 153,000원과 25일 납부 기한을 넣는다. |
| 방문 차량 등록 | “내일 방문 차량 십이가 삼사오육 등록해 주세요.” | 번호와 방문일을 다시 읽고, 동의하면 차량 탭에 12가3456과 방문 날짜를 표시한다. |

저장할 내용에 동의할 때 “네, 맞아요”라고 말하거나 브라우저 통화 화면에서 1번을 누른다. 수정하려면 바꿀 내용을 말하거나 2번을 누른다.

```powershell
docker compose build app
docker compose run --rm -T maintenance alembic upgrade head
docker compose run --rm -T maintenance python -m app.db.provision
docker compose run --rm -T maintenance python -m seed
docker compose run --rm -T app python -m app.voice.prepare_audio
docker compose run --rm -e LLM_PROVIDER=rule maintenance python -m app.voice.text_simulator
```

## 재전화와 공지 안내

```powershell
docker compose run --rm -T -e LLM_PROVIDER=rule maintenance python -m app.voice.text_simulator --lookup-demo
```

시뮬레이터의 기본 가상 발신번호는 101동 1203호의 `010-0000-1203`이다. 촬영 대본의 주방 누수 일정을 듣고 싶으면 먼저 `--demo`로 접수하고, 담당자 상세에서 12월 12일 14:00으로 저장한다. 공지는 갱신 시각과 설정된 시작·종료 시각을 한국 시간으로 읽어 준다. 해당 공지가 없거나 `.env`의 `NOTICE_STALE_HOURS`(기본 24시간)를 넘기면 관리사무소 연결을 제안한다. 입주민이 동의하면 연결 요청을 기록한다.

## 촬영용 전체 데모

`.env`의 `SMS_PROVIDER`는 `mock`을 쓴다. `STAFF_PASSWORD`와 기존 브라우저 음성 설정을 적용하고, 필요한 경우 촬영 전에 예시 접수를 초기화한다.

```powershell
docker compose up -d --build --wait app
docker compose run --rm -T maintenance python -m seed --reset-demo-tickets
docker compose exec -T app python -m app.voice.video_demo --visit 2026-12-12T14:00
```

데모는 합성한 입주민 음성을 브라우저 통화의 WebSocket에 보내고, 담당자 화면의 일정 저장 폼을 제출한 뒤 다시 전화를 건다. 한 접수의 `RECEIVED` 저장, 모의 접수 문자, 일정 저장, 모의 일정 문자, 재전화 안내를 차례로 확인한다. 각 단계와 담당자 상세 주소를 터미널에 출력한다.

화면을 촬영할 때는 [브라우저 통화](http://127.0.0.1:8000/call)와 [담당자 접수 목록](http://localhost:8000/staff/tickets)을 연다. 접수번호를 확인한 뒤 같은 건의 상세를 열어 진행한다.

1. 브라우저에서 “물이 새요”, “욕실 천장에서 어제부터 가끔 물이 새요”, “근처에 전등이나 콘센트는 없어요”라고 한통의 질문에 답한다. 첫 되읽기 뒤에 “아니요, 욕실 말고 주방이에요”라고 정정한다. 주방으로 다시 안내하면 “네, 맞아요”, 추가 도움 질문에는 “없습니다”라고 말한다.
2. 담당자 상세의 **보낸 문자**에서 접수번호와 관리사무소 번호를 보여 준다.
3. 방문 일정에 `2026-12-12`와 `14:00`을 입력하고 저장한다. 일정 문자의 `12월 12일(토) 오후 2시`를 보여 준다.
4. 브라우저로 다시 전화해 “주방 누수 건 기사님은 언제 오세요?”라고 묻는다.

### 촬영용 초기화

촬영 중 만든 접수를 지우고 기본 CSV의 접수 상태와 방문 일정으로 돌아갈 때 실행한다.

```powershell
docker compose run --rm -T maintenance python -m seed --reset-demo-tickets
```

가상 단지의 종료된 브라우저·시뮬레이터·테스트 통화와 해당 접수, 대화 기록, 문자 로그를 삭제한다. 기본 시드 접수의 상태와 일정은 `tickets.csv` 값으로 복원하고 해당 시드의 모의 문자 기록도 지운다. 외부 작업 키트를 썼다면 같은 `--data-dir`을 함께 지정한다.

## 문자 업체와 Twilio 전화 연결 준비

- **국내 문자.** 솔라피 계정의 등록 발신번호, `SOLAPI_API_KEY`, `SOLAPI_API_SECRET`, `SOLAPI_SENDER`를 준비한다. 발송 업체와 번호가 확정되면 `SMS_PROVIDER=solapi`로 전환한다. [솔라피 API 인증](https://solapi.com/developers/api/authentication-api-key) · [발신번호 안내](https://solapi.dev/guides/faq)
- **Twilio 문자.** 자유 문구를 지원하는 계정에서 발송 권한이 있는 `PHONE_NUMBER`와 `PHONE_ACCOUNT_SID`, `PHONE_AUTH_TOKEN`을 준비한다. `SMS_PROVIDER=twilio`로 전환할 수 있다. 체험 계정의 SMS는 Twilio가 제공하는 문구로 제한된다. [Messages API](https://www.twilio.com/docs/messaging/api/message-resource) · [체험 제한](https://www.twilio.com/docs/usage/trials#pre-defined-content)
- **Twilio 전화.** 계정 이메일과 테스트 전화를 걸 본인 휴대폰 번호를 인증한다. Console의 **Try out Voice → Inbound**에서 인증 번호와 배정된 체험 번호를 확인한다. 미국 번호는 배정 및 가입 국가 조건을 Console에서 확인한다. 현재 체험 계정은 `<Stream>`과 `<ConversationRelay>`를 지원하지 않으므로 한통의 실시간 전화 연결에는 이를 지원하는 계정이 필요하다. [Voice 체험](https://www.twilio.com/docs/usage/trials/try-out-voice) · [국가 제한](https://www.twilio.com/docs/usage/trials#geographic-restrictions)
- **Cloudflare Tunnel.** Cloudflare 계정, 관리 중인 도메인의 공개 호스트명, Windows 또는 Docker에서 실행할 `cloudflared`와 `TUNNEL_TOKEN`을 준비한다. `PUBLIC_BASE_URL`에는 `https://voice.example.com`처럼 공개 주소를 넣는다. Windows에서 커넥터를 실행하면 원본 주소는 `http://127.0.0.1:8000`이고 같은 Compose 네트워크의 커넥터에서는 `http://app:8000`을 쓴다. 전화 채널을 구현한 뒤 Twilio의 **A call comes in**에 HTTPS `POST` 웹훅을 등록하고 `X-Twilio-Signature`를 검증한다. 공개 경로는 전화 웹훅으로 제한한다. [Cloudflare 터널 설정](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/get-started/create-remote-tunnel/) · [Twilio 웹훅 보안](https://www.twilio.com/docs/usage/webhooks/webhooks-security)

## 기준 문서 동기화

원본을 수정한 뒤 저장소 루트에서 실행한다. `docs/`의 네 기준 문서를 상위 `SVC_Seoul_AI` 폴더의 원본으로 덮어쓴다.

```powershell
.\scripts\sync-docs.ps1
```
