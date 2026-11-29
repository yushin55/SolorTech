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

## 5-1. R2 기상 공유 캐시 (Cloud Run에서는 사실상 필수)

새 후보지의 30년 기상(지점당 수 MB)을 Cloudflare R2에 저장해, 인스턴스가 바뀌거나 재배포해도 Open-Meteo에서 다시 받지 않게 한다.
Cloud Run은 요청이 없으면 인스턴스를 0대로 줄이고, 그때 메모리 위 디스크에 받아둔 기상 파일도 함께 사라진다. R2 없이 쓰면 이미지에 없는 지점은 인스턴스가 새로 뜰 때마다 다시 받는다.
R2 무료 범위(저장 10GB, 쓰기 월 100만·읽기 월 1,000만 건, 전송료 없음) 안에서 충분하다.

1. Cloudflare 대시보드 → R2 → 버킷 만들기 (예: `soomyeon-weather`)
2. R2 → API 토큰 관리 → **객체 읽기·쓰기** 권한, 위 버킷만 선택 → Access Key ID / Secret Access Key 발급
3. 비밀값 저장(직접 붙여넣기) + 실행 계정 권한은 4단계에서 이미 부여됨

```bash
read -s KEY && printf '%s' "$KEY" | gcloud secrets create r2-access-key-id --data-file=- && unset KEY
read -s KEY && printf '%s' "$KEY" | gcloud secrets create r2-secret-access-key --data-file=- && unset KEY

gcloud builds submit --config cloudbuild.yaml --substitutions=\
_DATA_REPO=소유자/데이터레포,_R2_BUCKET=soomyeon-weather,_R2_ENDPOINT=https://<계정ID>.r2.cloudflarestorage.com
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
| Firestore | 저장 1GiB, 하루 읽기 5만·쓰기 2만 | 발전량 캐시는 건당 약 100KB·읽기 2회라 여유 |
| Secret Manager | 소량 무료 | 토큰 1~3개라 사실상 0 |
| Cloudflare R2 (선택) | 저장 10GB, 쓰기 월 100만·읽기 월 1,000만 건, 전송료 없음 | 지점당 수 MB라 수천 지점까지 무료 |
- Render의 SQLite 데이터는 옮기지 않는다(원래 재배포마다 초기화됨). 데모 프로젝트는 첫 기동 때 Firestore에 다시 만들어진다.

## 분석이 빨라지는 원리

| 단계 | 저장 위치 | 효과 |
| --- | --- | --- |
| 발전량(③) 계산 결과 | 메모리 + Firestore (`solar_energy_cache`) | 위치·설비·기상 기간이 같으면 재계산 없음. 공사비·단가만 바꾼 재분석은 약 0.1초 |
| 30년 기상 (파싱된 표) | 메모리 (최근 2개 지점) | 같은 지점에서 설비만 바꾼 재분석은 파일을 다시 읽지 않음 |
| 30년 기상 (원본 파일) | 이미지(기준 발전소·데모) + R2(새 지점, 선택) | 새 후보지도 한 번 받은 뒤에는 다운로드 없음 |
| 태양 위치 | 메모리 | 한 분석 안에서 3번 하던 계산을 1번으로 |

CPU 1코어 측정(30년, 기상 파일은 로컬 캐시): 첫 분석 6.2초 → 3.3초, 공사비 수정 후 재분석 6.1초 → 0.11초, 용량 수정 후 재분석 6.2초 → 0.9초.
캐시는 같은 입력에만 쓰이므로 결과는 캐시 사용 여부와 관계없이 같다(테스트로 확인). 엔진·pvlib 버전이 바뀌면 자동으로 새로 계산한다.

## 새 후보지의 기상자료가 오래 걸리는 이유

Open-Meteo 무료 API는 IP당 **분당 600회, 시간당 5,000회, 하루 10,000회**까지이고, 2주가 넘는 기간을 한 번에 요청하면 여러 회로 계산한다.
30년 시간별 자료는 한 지점만으로도 수백 회 이상으로 계산되므로 **1분 안에 다 받을 수 없다.** Cloud Run·Render의 외부 IP는 다른 서비스와 공유될 수 있어 한도에 더 빨리 닿을 수도 있다.

그래서 이렇게 처리한다.

- 3년씩 나눠 요청하고, 분당 한도 아래(기본 450, `OPEN_METEO_MINUTE_BUDGET`)로 속도를 맞춘다.
- 한도에 걸리면(429) 실패하지 않고 받은 연도는 저장한 채 `Retry-After`만큼 기다렸다 이어 받는다.
- 화면은 분석 전에 `POST /api/candidates/{id}/weather`를 25초 단위로 반복 호출해 "기상자료 준비 중 n/30년"을 보여 준다(Vercel 프록시는 첫 응답을 120초까지만 기다림).
- 새 후보지를 만들면 그 즉시 뒤에서 받기 시작하므로, 설계를 입력하는 동안 준비된다.
- 한 번 받은 연도는 이미지·R2에 남아 다시 받지 않는다. 빌드 때는 데모 후보지부터 5분(`PREFETCH_BUDGET_SECONDS`)까지 미리 받는다.

완전히 없애려면 장기적으로 한반도 ERA5 전체를 한 번 받아 R2에 두는 방법이 있다(Copernicus 계정 필요, 수 GB).

## 알아둘 점

- **첫 요청 지연**: 요청이 없으면 인스턴스가 0대가 되므로 그 뒤 첫 요청은 기동 시간(수 초)이 더 걸린다.
- **새 후보지**: 이미지에 없는 지역은 첫 분석 전에 30년 기상을 받는다(위 절 참고). R2를 켜면 그 뒤로는 어느 인스턴스에서도 다시 받지 않는다.
- **Firestore 무료 한도**: 하루 읽기 5만 회. 작업공간 새로고침이 문서를 여러 개 읽으므로, 사용자가 많아지면 콘솔 사용량을 확인한다.
- **비용 상한**: `cloudbuild.yaml`에서 `--max-instances=3`으로 동시 인스턴스를 제한했다.
- Render로 돌아가야 하면 `render.yaml`은 그대로 동작한다(`RUN_MODE` 기본값은 background).
