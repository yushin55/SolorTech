"""Let build scripts reuse the server's Firestore weather cache.

The running server keeps every downloaded Open-Meteo year in Firestore. Without
this, each Docker build re-downloads the same 30-year records into a throwaway
image cache and spends the shared free quota (5,000 calls an hour) that live
analyses need. With the build's Firebase key (BuildKit secret), already cached
years are read from Firestore and newly fetched ones are stored there too.
"""

import os
from pathlib import Path

KEY = Path("/run/secrets/firebase-key.json")


def use_shared_weather_cache(key=KEY):
    if os.getenv("STORAGE_BACKEND", "").lower() != "firestore" or not os.getenv("FIREBASE_PROJECT_ID"):
        return False
    if not Path(key).is_file():
        return False
    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(key)
    try:
        from app import weather
        from app.store import FirestoreRepository

        weather.configure_store(FirestoreRepository())
    except Exception as error:  # 캐시 없이도 빌드는 계속한다
        print(f"참고: Firestore 기상 캐시를 쓰지 못했습니다({type(error).__name__}). Open-Meteo에서 직접 받습니다.")
        return False
    print("기상 캐시: 서버와 같은 Firestore 캐시 사용 (이미 받은 연도는 다시 요청하지 않음)")
    return True
