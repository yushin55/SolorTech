"""Optional shared file cache on Cloudflare R2 (S3-compatible).

Used for weather files so that a site's 30-year record is downloaded from
Open-Meteo once and then shared by every instance and survives redeploys.
R2 has no egress fees; its free tier covers 10 GB stored, 1M writes and 10M
reads a month, far above this app's needs.

Enabled only when all of R2_ENDPOINT, R2_BUCKET, R2_ACCESS_KEY_ID and
R2_SECRET_ACCESS_KEY are set. Every call is best effort: a failure is logged
and treated as a cache miss, never as an analysis error.
"""

import logging
import os
import threading

logger = logging.getLogger(__name__)
_client = None
_lock = threading.Lock()


def _settings():
    keys = ("R2_ENDPOINT", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    values = {key: os.getenv(key, "").strip() for key in keys}
    return values if all(values.values()) else None


def enabled():
    return _settings() is not None


def _get_client():
    global _client
    settings = _settings()
    if settings is None:
        return None, None
    with _lock:
        if _client is None:
            import boto3
            from botocore.config import Config

            _client = boto3.client(
                "s3", endpoint_url=settings["R2_ENDPOINT"], region_name="auto",
                aws_access_key_id=settings["R2_ACCESS_KEY_ID"],
                aws_secret_access_key=settings["R2_SECRET_ACCESS_KEY"],
                config=Config(connect_timeout=5, read_timeout=30, retries={"max_attempts": 2}))
    return _client, settings["R2_BUCKET"]


def download(key, path):
    """Copy object ``key`` to local ``path``. True if it existed."""
    client, bucket = _get_client()
    if client is None:
        return False
    temporary = f"{path}.part"
    try:
        client.download_file(bucket, key, temporary)
        os.replace(temporary, path)
        return True
    except Exception as error:  # missing object or network: a cache miss
        code = getattr(error, "response", {}).get("Error", {}).get("Code") if hasattr(error, "response") else None
        if code not in ("404", "NoSuchKey", "NotFound"):
            logger.warning("R2 download failed for %s: %s", key, error)
        try:
            os.remove(temporary)
        except OSError:
            pass
        return False


def upload(path, key):
    """Store local ``path`` as ``key``. Errors are logged, not raised."""
    client, bucket = _get_client()
    if client is None:
        return False
    try:
        client.upload_file(str(path), bucket, key)
        return True
    except Exception as error:
        logger.warning("R2 upload failed for %s: %s", key, error)
        return False
