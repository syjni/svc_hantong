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

## 기준 문서 동기화

원본을 수정한 뒤 저장소 루트에서 실행한다. `docs/`의 네 기준 문서를 상위 `SVC_Seoul_AI` 폴더의 원본으로 덮어쓴다.

```powershell
.\scripts\sync-docs.ps1
```
