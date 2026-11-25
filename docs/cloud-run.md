# 백엔드 Cloud Run 이전 가이드

프론트(Vercel)는 그대로 두고, 백엔드만 Render 무료 → Google Cloud Run(Firebase 프로젝트)으로 옮긴다.
저장소는 Firestore, 원본 자료는 지금처럼 비공개 데이터 레포에서 빌드할 때만 받는다.

| | Render 무료 (이전) | Cloud Run (이후) |
| --- | --- | --- |
| CPU / 메모리 | 0.1 vCPU / 512MB | 1 vCPU / 1GiB (요청 중에만 과금) |
| 저장 | 로컬 SQLite (재배포 시 초기화) | Firestore |
| 잠들기 | 15분 무활동 → 깨는 데 약 1분 | 요청 없으면 0대 → 몇 초 안에 기동 |
| 분석 실행 | 백그라운드 스레드 | 요청 안에서 계산 (`RUN_MODE=sync`) |

## 0. 준비물

- Firebase 프로젝트 (없으면 새로 생성) — 아래 `PROJECT_ID`
- [gcloud CLI](https://cloud.google.com/sdk/docs/install) 설치 후 `gcloud auth login`
- 비공개 데이터 레포 읽기 전용 GitHub 토큰 (Render Secret File `data_token`과 같은 것)

## 1. Blaze 요금제 + 예산 알림 (콘솔에서 직접)

1. Firebase 콘솔 → 프로젝트 설정 → 사용량 및 결제 → **Blaze로 업그레이드** (결제 계정 연결)
2. Google Cloud 콘솔 → 결제 → **예산 및 알림** → 예: 월 5,000원, 50%·90%·100%에서 메일 알림
   - Cloud Run 무료 사용량(월 vCPU 18만 초 등) 안에서는 과금되지 않지만, 사고 방지용으로 꼭 설정한다.

## 2. Firestore 데이터베이스

Firebase 콘솔 → Firestore Database → 데이터베이스 만들기 → **Native 모드**, 위치 `asia-northeast3 (서울)`.

## 3. API·저장소·비밀값 (터미널)

```bash
gcloud config set project PROJECT_ID

gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com secretmanager.googleapis.com firestore.googleapis.com

gcloud artifacts repositories create soomyeon \
  --repository-format=docker --location=asia-northeast3

# 배포할 때마다 이미지가 쌓이면 무료 저장량(0.5GB)을 넘으므로 최신 2개만 남긴다
cat > /tmp/cleanup.json <<'EOF'
[{"name": "keep-latest-2", "action": {"type": "Keep"}, "mostRecentVersions": {"keepCount": 2}},
 {"name": "delete-rest", "action": {"type": "Delete"}, "condition": {"tagState": "ANY"}}]
EOF
gcloud artifacts repositories set-cleanup-policies soomyeon \
  --location=asia-northeast3 --policy=/tmp/cleanup.json --no-dry-run

# 토큰은 직접 붙여넣기 (화면·기록에 남기지 않으려면 read -s 사용)
read -s DATA_TOKEN && printf '%s' "$DATA_TOKEN" | \
  gcloud secrets create data-token --data-file=- && unset DATA_TOKEN
```

## 4. 권한

빌드·실행 모두 기본 Compute 서비스 계정을 쓴다.

```bash
NUMBER=$(gcloud projects describe PROJECT_ID --format='value(projectNumber)')
SA="$NUMBER-compute@developer.gserviceaccount.com"
for ROLE in roles/secretmanager.secretAccessor roles/run.admin roles/iam.serviceAccountUser \
            roles/artifactregistry.writer roles/logging.logWriter roles/datastore.user; do
  gcloud projects add-iam-policy-binding PROJECT_ID --member="serviceAccount:$SA" --role="$ROLE" --condition=None
done
```

## 5. 배포

레포 루트에서:

```bash
gcloud builds submit --config cloudbuild.yaml --substitutions=_DATA_REPO=소유자/데이터레포
```

빌드에서 원본 자료 가공 → 보정 모델 → **평년(1991–2020) 기상 미리받기**까지 하므로 첫 빌드는 오래 걸린다.
끝나면 주소 확인:

```bash
gcloud run services describe soomyeon-api --region asia-northeast3 --format='value(status.url)'
curl "$(gcloud run services describe soomyeon-api --region asia-northeast3 --format='value(status.url)')/api/health"
```

## 6. 프론트 연결

`frontend/vercel.json`의 `/api/:path*` 목적지를 위 주소로 바꾸고 커밋 → Vercel 재배포.

```json
{ "source": "/api/:path*", "destination": "https://soomyeon-api-XXXX.asia-northeast3.run.app/api/:path*" }
```

## 7. 정리

- 새 주소에서 분석 1건이 정상 완료되는지 확인한 뒤 Render 서비스를 정지한다.
- **UptimeRobot은 대상만 Cloud Run 주소의 `/api/health`로 바꾼다.** 5분 핑은 월 약 9천 건이라 무료 요청량(월 200만 건)에 비해 미미하고, 인스턴스를 데워 첫 요청 지연을 줄인다(보장은 아님).

## 비용이 생길 수 있는 곳

결제수단 등록이 필요한 종량제지만, 아래 범위 안이면 0원이다.

| 항목 | 무료 범위 | 넘는 경우 |
| --- | --- | --- |
| Cloud Run | 월 vCPU 18만 초, 메모리 36만 GiB초, 요청 200만 건 | 분석이 하루 수천 건 수준이 되어야 넘음 |
| Cloud Build | 월 2,500분 (기본 e2-standard-2 머신만) | 빌드 머신을 바꾸면 분당 과금 |
| Artifact Registry | 저장 0.5GB | 1GB당 월 0.10달러 → 정리 정책으로 최신 2개만 유지 |
| Firestore | 저장 1GiB, 하루 읽기 5만·쓰기 2만 | 초과분만 과금 |
| Secret Manager | 소량 무료 | 토큰 1개라 사실상 0 |
- Render의 SQLite 데이터는 옮기지 않는다(원래 재배포마다 초기화됨). 데모 프로젝트는 첫 기동 때 Firestore에 다시 만들어진다.

## 알아둘 점

- **첫 요청 지연**: 요청이 없으면 인스턴스가 0대가 되므로 그 뒤 첫 요청은 기동 시간(수 초)이 더 걸린다.
- **새 후보지**: 이미지에 없는 지역은 첫 분석 때 30년 기상을 받는다(최대 10년씩 3번 요청). 같은 인스턴스가 살아 있는 동안은 다시 받지 않는다.
- **Firestore 무료 한도**: 하루 읽기 5만 회. 작업공간 새로고침이 문서를 여러 개 읽으므로, 사용자가 많아지면 콘솔 사용량을 확인한다.
- **비용 상한**: `cloudbuild.yaml`에서 `--max-instances=3`으로 동시 인스턴스를 제한했다.
- Render로 돌아가야 하면 `render.yaml`은 그대로 동작한다(`RUN_MODE` 기본값은 background).
