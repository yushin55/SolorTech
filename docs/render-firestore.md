# Render + Firestore(Spark) 구성 — 카드 없이

Cloud Run·R2는 결제수단 등록이 필요하다. 카드 없이 가려면 계산은 지금처럼 Render 무료에서 하고,
**재배포하면 사라지던 것들을 Firestore(Firebase Spark 무료 요금제)에 저장**한다.

| 저장하는 것 | 효과 |
| --- | --- |
| 프로젝트·후보지·설계·분석 결과 | 재배포해도 남음 (지금은 재배포마다 초기화) |
| 발전량(③) 계산 결과 | 같은 위치·설비면 재계산 없음. 공사비·단가만 바꾼 재분석이 거의 즉시 |
| 새 후보지의 30년 기상자료 | Open-Meteo에서 한 번만 받음. 재배포 후에도 다시 받지 않음 |

Spark 무료 한도: 저장 1GiB, 하루 읽기 5만·쓰기 2만. 넘으면 과금이 아니라 그날 요청이 거절되고,
앱은 캐시를 못 쓴 것으로 보고 다시 계산한다(분석이 실패하지는 않음).
기상자료는 지점당 약 6MB·쓰기 약 90회라 수십~백여 개 지점까지 여유가 있다.

## 1. Firebase 프로젝트 (Spark)

- Firebase 콘솔 → 프로젝트 만들기 → Google 애널리틱스는 끄기. 요금제는 Spark 그대로 둔다.
- Firestore Database → 데이터베이스 만들기 → **Native(프로덕션) 모드**,
  위치 **`asia-southeast1 (싱가포르)`** — Render 서버(싱가포르)와 같은 지역이라 빠르다. 위치는 나중에 못 바꾼다.
- 보안 규칙은 기본(모두 거부) 그대로 둔다. 서버는 관리자 키로 접속하므로 규칙의 영향을 받지 않는다.

## 2. 서비스 계정 키

프로젝트 설정(톱니바퀴) → 서비스 계정 → **새 비공개 키 생성** → JSON 파일이 내려받아진다.
이 파일은 데이터베이스 전체 권한이 있는 비밀번호다. 깃에 올리거나 채팅·메신저로 보내지 않는다.

## 3. Render 설정

Render 대시보드 → `soomyeon-api` 서비스:

1. **Environment → Secret Files → Add Secret File**: 파일 이름 `firebase-key.json`, 내용에 2단계 JSON 전체 붙여넣기
2. **Environment → Environment Variables**:

   | 키 | 값 |
   | --- | --- |
   | `STORAGE_BACKEND` | `firestore` |
   | `FIREBASE_PROJECT_ID` | Firebase 프로젝트 ID (예: `solartech-b3640`) |
   | `GOOGLE_APPLICATION_CREDENTIALS` | `/etc/secrets/firebase-key.json` |

   `DATA_REPO`와 Secret File `data_token`은 그대로 둔다.

## 4. 배포

GitHub에서 `cloud-run` 브랜치 PR을 main에 합친다 → Render가 자동으로 다시 배포한다.
첫 빌드는 데모 후보지의 평년 기상을 최대 5분까지 미리 받아서 평소보다 오래 걸린다.

## 5. 확인

- `https://soomyeon-api.onrender.com/api/health` 가 열리는지
- 같은 후보지를 두 번 분석 → 두 번째가 빠른지
- Firebase 콘솔 → Firestore에 `solar_projects`, `solar_energy_cache`, `solar_weather_cache` 컬렉션이 생겼는지
- 서버 로그에 `Firestore requires ...` 오류가 나면 3단계 환경변수와 파일 이름을 다시 확인한다.

나중에 카드를 등록할 수 있게 되면 `docs/cloud-run.md`대로 Cloud Run(CPU 1개)으로 옮기면 된다. 같은 Firestore를 그대로 쓴다.

## 원자료를 Firebase Storage에 두기

빌드 때 받는 원자료(K-water 실적, 설비정보 CSV, 발전실적 ZIP, 기상청 ASOS 관측소 자료)는 Firestore와 같은 Firebase 프로젝트의 Storage에 둔다.

1. Firebase 콘솔 → Storage → 시작하기. 위치는 무료 사용량이 적용되는 미국 리전(US-CENTRAL1 등)을 고른다. 버킷 이름은 보통 `<프로젝트ID>.firebasestorage.app`이다.
2. Google Cloud 콘솔 → Cloud Storage → 그 버킷 → **폴더 업로드**로 데이터 폴더(예: `SolarTech-data`)를 통째로 올린다. `.git` 폴더가 함께 올라가도 빌드에서 건너뛴다.
3. Render → Environment에 `DATA_BUCKET`(버킷 이름)과 `DATA_PREFIX`(올린 폴더 이름, 예: `SolarTech-data`)를 넣는다. 키는 이미 있는 Secret File `firebase-key.json`을 그대로 쓴다.
4. 자료를 바꾼 뒤에는 Render에서 **Clear build cache & deploy**로 다시 배포한다.

Storage가 비었거나 권한·네트워크 문제로 실패하면 빌드는 예전 비공개 데이터 레포(`DATA_REPO` + Secret File `data_token`)에서 받는다. Storage로 받는 것이 확인되면 둘 다 지워도 된다.
