"""Download the private raw data during the server build.

Raw K-water records and KMA files are kept out of the public code repository.
They live in Firebase Storage (the same project as Firestore), with the old
private GitHub data repository kept as a fallback while the move settles.

Usage (inside the Docker build):
    python scripts/fetch_data.py <destination>
        Firebase Storage first: DATA_BUCKET (+ DATA_PREFIX) with the service-account
        key in /run/secrets/firebase-key.json. Falls back to DATA_REPO with the
        GitHub token in /run/secrets/data_token.
    python scripts/fetch_data.py <owner/repo> <token-file> <destination>
        GitHub data repository only (old form, used by cloudbuild.yaml).
"""

import io
import os
import sys
import tarfile
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath


def extract(tar_bytes, destination):
    """Unpack a GitHub tarball, dropping its top-level ``owner-repo-sha/`` folder."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    count = 0
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as archive:
        for member in archive.getmembers():
            parts = PurePosixPath(member.name).parts[1:]
            if not parts or not (member.isfile() or member.isdir()):
                continue
            target = (destination / Path(*parts)).resolve()
            if root not in target.parents and target != root:
                raise ValueError(f"압축 경로가 대상 폴더 밖을 가리킵니다: {member.name}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.extractfile(member).read())
            count += 1
    return count


def download(repository, token):
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/tarball",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "User-Agent": "solartech-build"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        hint = {401: "토큰이 잘못되었거나 만료되었습니다.",
                404: "레포 이름이 틀렸거나 토큰에 이 레포 읽기 권한이 없습니다."}.get(exc.code, "")
        raise SystemExit(f"데이터 레포 다운로드 실패 (HTTP {exc.code}) {hint}") from exc


def _inside(root, relative):
    root = Path(root).resolve()
    target = (root / Path(*PurePosixPath(relative).parts)).resolve()
    if root not in target.parents:
        raise ValueError(f"파일 경로가 대상 폴더 밖을 가리킵니다: {relative}")
    return target


def from_bucket(blobs, prefix, destination):
    """Copy Storage objects under ``prefix`` into ``destination`` (folders kept, .git skipped)."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    prefix = prefix.strip("/")
    count = 0
    for blob in blobs:
        # 맥에서 올린 한글 파일명은 자모가 분리된 NFD일 수 있어, 빌드 스크립트의 이름 규칙(NFC)에 맞춘다.
        name = unicodedata.normalize("NFC", blob.name)
        prefix = unicodedata.normalize("NFC", prefix)
        if prefix:
            if not name.startswith(prefix + "/"):
                continue
            name = name[len(prefix) + 1:]
        parts = PurePosixPath(name).parts
        if not parts or name.endswith("/") or ".git" in parts or parts[-1] == ".DS_Store":
            continue
        target = _inside(destination, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        blob.download_to_filename(str(target))
        count += 1
    return count


def download_bucket(bucket, prefix, key_file, destination, token_file=None):
    """``key_file``: service-account JSON (Render). ``token_file``: short-lived OAuth access
    token printed by the Cloud Build service account (Cloud Run builds, no key file needed)."""
    from google.cloud import storage

    if token_file:
        from google.oauth2.credentials import Credentials

        credential = Credentials(Path(token_file).read_text(encoding="utf-8").strip())
        client = storage.Client(project=os.getenv("FIREBASE_PROJECT_ID") or None, credentials=credential)
    else:
        from google.oauth2 import service_account

        credential = service_account.Credentials.from_service_account_file(key_file)
        client = storage.Client(project=credential.project_id, credentials=credential)
    listing = client.list_blobs(bucket, prefix=(prefix.strip("/") + "/") if prefix.strip("/") else None)
    return from_bucket(listing, prefix, destination)


def secret(name):
    path = Path("/run/secrets") / name
    return path if path.is_file() and path.read_text(encoding="utf-8").strip() else None


def fetch(destination, environ=os.environ, secret=secret):
    """Firebase Storage first, GitHub data repository as a fallback. Returns the source used."""
    bucket = environ.get("DATA_BUCKET", "").strip()
    prefix = environ.get("DATA_PREFIX", "").strip()
    repository = environ.get("DATA_REPO", "").strip()
    errors = []
    if bucket:
        key = secret("firebase-key.json")
        token = secret("gcs_token")
        if key is None and token is None:
            errors.append("DATA_BUCKET이 있지만 firebase-key.json(또는 gcs_token) 시크릿 파일이 없습니다.")
        else:
            try:
                count = download_bucket(bucket, prefix, key, destination, token_file=None if key else token)
                if count:
                    print(f"Firebase Storage {bucket}/{prefix}: 파일 {count}개 → {destination}")
                    return "storage"
                errors.append(f"Firebase Storage {bucket}/{prefix}에 파일이 없습니다.")
            except Exception as error:  # 권한·네트워크: 레포로 넘어간다
                errors.append(f"Firebase Storage 다운로드 실패: {error}")
    if repository:
        token = secret("data_token")
        if token is None:
            errors.append("DATA_REPO가 있지만 data_token 시크릿 파일이 없습니다.")
        else:
            for message in errors:
                print("참고:", message, "- 데이터 레포로 받습니다.")
            count = extract(download(repository, token.read_text(encoding="utf-8").strip()), destination)
            print(f"데이터 레포 {repository}: 파일 {count}개 → {destination}")
            return "repo"
    raise SystemExit("원자료를 받지 못했습니다. " + " ".join(errors or [
        "Render 환경변수 DATA_BUCKET(Firebase Storage) 또는 DATA_REPO(데이터 레포)를 지정하세요."]))


def main(argv):
    if len(argv) == 2:
        fetch(argv[1])
        return
    if len(argv) != 4:
        raise SystemExit(__doc__)
    repository, token_file, destination = argv[1:]
    if not repository or "/" not in repository:
        raise SystemExit("DATA_REPO 환경변수에 '소유자/레포' 형식으로 데이터 레포를 지정하세요.")
    token = Path(token_file).read_text(encoding="utf-8").strip()
    if not token:
        raise SystemExit("data_token 시크릿 파일이 비어 있습니다.")
    count = extract(download(repository, token), destination)
    print(f"데이터 레포 {repository}: 파일 {count}개 → {destination}")


if __name__ == "__main__":
    main(sys.argv)
