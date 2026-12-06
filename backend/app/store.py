"""JSON repository with durable local SQLite and explicitly selected Firestore adapters."""
import json
import os
import sqlite3
import threading
import uuid
from pathlib import Path

# 목록·필터에 쓰는 작은 필드. Firestore에서는 문서 뿌리에 따로 두어, 큰 본문(시간별 결과 등)을
# 읽지 않고도 어느 프로젝트·설계의 것인지, 상태가 무엇인지 알 수 있게 한다.
META_FIELDS = ("id", "project_id", "candidate_id", "design_id", "run_id", "status",
               "created_at", "updated_at", "solartech_asset_id")


def meta_of(value):
    return {key: value[key] for key in META_FIELDS if key in value}


def matches(value, where):
    return all(value.get(key) == expected for key, expected in where.items())


class LocalRepository:
    storage = "local"

    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path, check_same_thread=False)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("CREATE TABLE IF NOT EXISTS documents (kind TEXT, id TEXT, data TEXT, PRIMARY KEY(kind,id))")
        self.connection.commit()
        self.lock = threading.RLock()
        self.deleted = set()

    def put(self, kind, value):
        payload = json.dumps(value, ensure_ascii=False, allow_nan=False)
        with self.lock, self.connection:
            if (kind, value["id"]) in self.deleted:
                return value
            self.connection.execute("INSERT OR REPLACE INTO documents(kind,id,data) VALUES(?,?,?)", (kind, value["id"], payload))
        return value

    def get(self, kind, identifier):
        with self.lock:
            row = self.connection.execute("SELECT data FROM documents WHERE kind=? AND id=?", (kind, identifier)).fetchone()
        return json.loads(row[0]) if row else None

    def list(self, kind, **where):
        with self.lock:
            rows = self.connection.execute("SELECT data FROM documents WHERE kind=? ORDER BY rowid", (kind,)).fetchall()
        return [value for value in (json.loads(row[0]) for row in rows) if matches(value, where)]

    def list_meta(self, kind, **where):
        return [meta_of(value) for value in self.list(kind, **where)]

    def delete(self, kind, identifier):
        with self.lock, self.connection:
            self.deleted.add((kind, identifier))
            self.connection.execute("DELETE FROM documents WHERE kind=? AND id=?", (kind, identifier))

    def close(self):
        self.connection.close()


class FirestoreRepository:
    """Versioned chunks avoid Firestore's 1 MiB document limit for hourly runs and uploads."""
    storage = "firestore"

    def __init__(self):
        import firebase_admin
        from firebase_admin import credentials, firestore

        project = os.getenv("FIREBASE_PROJECT_ID")
        emulator = os.getenv("FIRESTORE_EMULATOR_HOST")
        credential_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
        # On Cloud Run, Application Default Credentials come from the service's
        # identity, so no key file is needed; FIRESTORE_USE_ADC=true opts in.
        use_adc = os.getenv("FIRESTORE_USE_ADC", "").lower() == "true"
        if not project or not (emulator or credential_path or use_adc):
            raise RuntimeError("Firestore requires FIREBASE_PROJECT_ID and emulator, server credential or FIRESTORE_USE_ADC configuration.")
        options = {"projectId": project}
        if emulator:
            # The emulator accepts a non-sensitive placeholder credential and never contacts Google.
            from google.auth.credentials import AnonymousCredentials
            from google.cloud.firestore import Client
            self.client = Client(project=project, credentials=AnonymousCredentials())
        else:
            app_name = f"solar-{project}"
            try:
                app = firebase_admin.get_app(app_name)
            except ValueError:
                credential = credentials.Certificate(credential_path) if credential_path else credentials.ApplicationDefault()
                app = firebase_admin.initialize_app(credential, options, name=app_name)
            self.client = firestore.client(app=app)
        self.prefix = os.getenv("FIRESTORE_COLLECTION_PREFIX", "solar_")
        self.lock = threading.RLock()
        self.deleted = set()

    def _reference(self, kind, identifier):
        return self.client.collection(self.prefix + kind).document(identifier)

    def put(self, kind, value):
        with self.lock:
            if (kind, value["id"]) in self.deleted:
                return value
            return self._put(kind, value)

    def _put(self, kind, value):
        payload = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        ref = self._reference(kind, value["id"])
        version = uuid.uuid4().hex
        pieces = [payload[i:i + 350000] for i in range(0, len(payload), 350000)]
        for index, piece in enumerate(pieces):
            ref.collection("chunks").document(f"{version}_{index}").set({"data": piece})
        old = ref.get().to_dict() or {}
        ref.set({"version": version, "parts": len(pieces), "meta": meta_of(value)})
        for index in range(old.get("parts", 0)):
            ref.collection("chunks").document(f"{old['version']}_{index}").delete()
        return value

    def get(self, kind, identifier, root=None):
        ref = self._reference(kind, identifier)
        for _ in range(3):
            item = root if root is not None else ref.get().to_dict()
            root = None
            if not item:
                return None
            pieces = [ref.collection("chunks").document(f"{item['version']}_{i}").get().to_dict() for i in range(item["parts"])]
            if all(piece is not None for piece in pieces):
                return json.loads("".join(piece["data"] for piece in pieces))
            # An update may switch the root version and retire old chunks during a read.
        raise RuntimeError("Firestore record changed repeatedly while reading. Retry the request.")

    def _roots(self, kind):
        """(id, root, meta) for every record; reads only the small root documents.

        Records saved before roots carried ``meta`` are read once in full and get it added.
        """
        for record in self.client.collection(self.prefix + kind).stream():
            root = record.to_dict() or {}
            meta = root.get("meta")
            if meta is None:
                value = self.get(kind, record.id, root)
                if value is None:
                    continue
                meta = meta_of(value)
                try:
                    record.reference.update({"meta": meta})
                except Exception:  # noqa: BLE001 - a missing summary only costs a full read next time
                    pass
            yield record.id, root, meta

    def list(self, kind, **where):
        """Full records whose summary fields equal ``where`` (e.g. project_id=...); others are not read."""
        found = []
        for identifier, root, meta in self._roots(kind):
            if matches(meta, where):
                value = self.get(kind, identifier, root)
                if value is not None and matches(value, where):
                    found.append(value)
        return found

    def list_meta(self, kind, **where):
        """Only the small summary fields (``META_FIELDS``), without reading record bodies."""
        return [meta for _, _, meta in self._roots(kind) if matches(meta, where)]

    def delete(self, kind, identifier):
        with self.lock:
            self.deleted.add((kind, identifier))
            ref = self._reference(kind, identifier)
            for part in ref.collection("chunks").stream():
                part.reference.delete()
            ref.delete()

    def close(self):
        self.client.close()


def create_repository():
    mode = os.getenv("STORAGE_BACKEND", "local").lower()
    if mode == "firestore":
        return FirestoreRepository()
    if mode != "local":
        raise RuntimeError("STORAGE_BACKEND must be local or firestore")
    default_path = Path(__file__).resolve().parents[1] / "data" / "solar.sqlite3"
    return LocalRepository(os.getenv("LOCAL_DB_PATH") or str(default_path))
