# Render 배포용 백엔드 이미지 (빌드 컨텍스트: 레포 루트)
# 비공개 데이터 레포의 K-water·기상청 원본 자료로 import_data → build_calibration을 빌드 중에
# 실행해 가공 자료와 보정 모델만 이미지에 넣는다. 팀 v8 예측식용 관측소 ZIP도 작은 파일로 바꿔 넣는다. 원본은 같은 단계에서 지워 레이어에도 남지 않는다.
FROM python:3.11-slim
WORKDIR /app
# 스레드마다 malloc 영역을 따로 만들지 않게 2개로 제한해 무료 인스턴스 512MB 안에서 메모리가 계속 늘지 않게 한다.
# pyarrow 기본 jemalloc 풀은 Overture 건물 자료를 읽은 메모리를 OS에 돌려주지 않아 쌓인다(측정: 690MB 잔류).
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MALLOC_ARENA_MAX=2 ARROW_DEFAULT_MEMORY_POOL=system

COPY backend/requirements.lock ./requirements.lock
RUN pip install --no-cache-dir -r requirements.lock

COPY backend/app ./app
COPY backend/scripts ./scripts

# 원본 자료(K-water 실적·기상청 관측)는 공개 코드 레포에 두지 않고 Firebase Storage에서 받는다.
#  - Render 환경변수 DATA_BUCKET = Storage 버킷 이름, DATA_PREFIX = 버킷 안 폴더 (비밀 아님)
#  - Render Secret File "firebase-key.json" = Firestore에 쓰는 것과 같은 서비스 계정 키
#    (Render는 빌드 비밀 ID의 영문·숫자·_·- 밖 글자를 _로 바꾼다: firebase-key.json → firebase-key_json)
#  - Cloud Build(Cloud Run 배포)는 키 파일 대신 빌드 계정의 1시간짜리 접근 토큰을 "gcs_token"으로 넘긴다.
#  - Storage가 비었거나 실패하면 예전 비공개 데이터 레포(DATA_REPO + Secret File "data_token")로 받는다.
#    (시크릿은 BuildKit 시크릿으로만 마운트되어 이미지에 남지 않는다)
ARG DATA_BUCKET
# 빌드 스크립트가 서버와 같은 Firestore 기상 캐시를 쓰게 한다(Open-Meteo 무료 한도 절약).
ARG STORAGE_BACKEND
ARG FIREBASE_PROJECT_ID
ARG DATA_PREFIX
ARG DATA_REPO
RUN --mount=type=secret,id=firebase-key_json,target=/run/secrets/firebase-key.json,required=false \
    --mount=type=secret,id=data_token,required=false \
    --mount=type=secret,id=gcs_token,required=false \
    python scripts/fetch_data.py /raw \
 && mkdir -p /app/data \
 && python scripts/import_data.py /raw \
 && (python scripts/import_optional.py /raw \
     || echo "WARNING: 설비정보·발전실적 가져오기 실패 - 해당 화면은 비어 있습니다") \
 && (python scripts/build_calibration.py \
     || echo "WARNING: 보정 모델 생성 실패 - 물리 모델만으로 실행됩니다") \
 && (python scripts/build_v8_weather.py /raw \
     || echo "참고: 데이터 레포에 v8 관측소 ZIP 없음 - 코드에 포함된 관측 자료(app/v8)를 씁니다") \
 && (python scripts/prefetch_weather.py \
     || echo "WARNING: 평년 기상 미리받기 실패 - 첫 분석 때 내려받습니다") \
 && rm -rf /raw

EXPOSE 8000
# Render는 PORT 환경변수를 넘겨준다. 없으면 8000.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
