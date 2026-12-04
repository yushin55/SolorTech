# 백엔드를 Firebase 프로젝트(Cloud Run)로 통합

Render를 쓰지 않고, 같은 Firebase 프로젝트(`solartech-f743c`) 안에서 모두 돌린다.

| 역할 | 이전 | 이후 |
| --- | --- | --- |
| 서버(계산) | Render 무료 0.1 vCPU / 512MB, 싱가포르 | **Cloud Run** 1 vCPU / 1GiB, 서울 |
| 저장 | Firestore | Firestore (그대로) |
| 원자료 | Firebase Storage (Render 키 파일로 받음) | Firebase Storage (빌드 계정 권한, 키 파일 없음) |
| 키·비밀값 | Render Environment | **Secret Manager** |
| 화면 | Vercel | Vercel (그대로, `/api` 목적지만 바꿈) |

- 분석은 요청 안에서 계산한다(`RUN_MODE=sync`). 1 vCPU라 Render(0.1 vCPU)보다 훨씬 빨라 Vercel 120초 안에 끝난다.
- 무료 사용량: 요청 기반 과금은 월 vCPU 18만 초, 메모리 36만 GiB초, 요청 200만 건. 데모·팀 테스트 규모에서는 0원.
- 기존 Render는 전환이 확인될 때까지 그대로 둔다(문제가 생기면 Vercel 목적지만 되돌림).

모든 명령은 **Cloud Shell**(console.cloud.google.com 오른쪽 위 `>_` 아이콘)에서 실행한다. 설치할 것이 없다.

## 1. 프로젝트 선택·API 켜기

```bash
gcloud config set project solartech-f743c
gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com secretmanager.googleapis.com
gcloud artifacts repositories create solartech --repository-format=docker --location=asia-northeast3
# 이미지가 쌓여 무료 저장량(0.5GB)을 넘지 않게 최신 2개만 남김
cat > /tmp/cleanup.json <<'EOF'
[{"name": "keep-latest-2", "action": {"type": "Keep"}, "mostRecentVersions": {"keepCount": 2}},
 {"name": "delete-rest", "action": {"type": "Delete"}, "condition": {"tagState": "ANY"}}]
EOF
gcloud artifacts repositories set-cleanup-policies solartech --location=asia-northeast3 \
  --policy=/tmp/cleanup.json --no-dry-run
```

## 2. 권한 (빌드·실행 모두 기본 Compute 서비스 계정)

```bash
NUMBER=$(gcloud projects describe solartech-f743c --format='value(projectNumber)')
SA="$NUMBER-compute@developer.gserviceaccount.com"
for ROLE in roles/run.admin roles/iam.serviceAccountUser roles/artifactregistry.writer \
            roles/logging.logWriter roles/datastore.user roles/storage.objectViewer \
            roles/secretmanager.secretAccessor roles/secretmanager.viewer; do
  gcloud projects add-iam-policy-binding solartech-f743c --member="serviceAccount:$SA" --role="$ROLE" --condition=None -q >/dev/null
done
```

## 3. 비밀값 (Render Environment에 있는 값을 그대로)

값은 화면에 보이지 않게 `read -s`로 붙여넣는다(붙여넣고 Enter). 없는 키는 건너뛴다.

```bash
for NAME in vworld-api-key vworld-relay-secret gg-climate-api-key law-api-oc kakao-rest-api-key; do
  echo "$NAME 값 붙여넣기 (없으면 그냥 Enter):"
  read -s VALUE
  [ -n "$VALUE" ] && printf '%s' "$VALUE" | gcloud secrets create "$NAME" --data-file=- && echo "  저장"
  unset VALUE
done
```

| Secret Manager 이름 | Render 환경변수 |
| --- | --- |
| vworld-api-key | VWORLD_API_KEY |
| vworld-relay-secret | VWORLD_RELAY_SECRET |
| gg-climate-api-key | GG_CLIMATE_API_KEY |
| law-api-oc | LAW_API_OC (있으면) |
| kakao-rest-api-key | KAKAO_REST_API_KEY (있으면) |

## 4. 배포

```bash
git clone https://github.com/Ljihy2on/SolorTech.git && cd SolorTech
gcloud builds submit --config cloudbuild.yaml
```

빌드 로그에서 확인:
- `Firebase Storage solartech-f743c.firebasestorage.app/SolarTech-data: 파일 43개`
- `v8 관측 자료: 486,424일, 관측소 88곳`

주소 확인:

```bash
URL=$(gcloud run services describe solartech-api --region asia-northeast3 --format='value(status.url)')
echo $URL; curl -s $URL/api/health
```

이후 코드가 바뀌면 Cloud Shell에서 `cd SolorTech && git pull && gcloud builds submit --config cloudbuild.yaml`.

## 5. 화면 연결 (전환)

`frontend/vercel.json`에서 `/api/:path*` 목적지를 4단계 주소로 바꾸고 push → Vercel 자동 배포.

```json
{ "source": "/api/:path*", "destination": "https://solartech-api-XXXX.asia-northeast3.run.app/api/:path*" }
```

되돌릴 때는 목적지를 `https://soomyeon-api.onrender.com/api/:path*`로.

## 6. 정리 (전환이 확인된 뒤)

- 분석 1건, 지도 선택, 규제 판정이 정상인지 확인한 뒤 Render 서비스를 Suspend.
- Render에만 있던 `firebase-key.json`(서비스 계정 키)은 Firebase 콘솔 → 프로젝트 설정 → 서비스 계정에서 폐기.

## 비용이 생길 수 있는 곳

| 항목 | 무료 범위 | 비고 |
| --- | --- | --- |
| Cloud Run | 월 vCPU 18만 초, 메모리 36만 GiB초, 요청 200만 건 | `--max-instances=2`로 상한 |
| Cloud Build | 월 2,500분 (기본 머신) | 빌드 1회 약 10분 |
| Artifact Registry | 0.5GB | 최신 2개만 유지 |
| Firestore / Storage | 기존과 같음 | |
| Secret Manager | 비밀값 6개·월 1만 회 접근 | 5개 사용 |

예산 알림(이미 설정)이 그대로 적용된다.
