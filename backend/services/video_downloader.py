"""Download + integrity validation of generated clips."""
import json
import random
import subprocess
import time
from pathlib import Path
from typing import Callable

import httpx

from providers.base import ProviderError, StatusResult, VideoProvider
from utils.config import settings
from utils.logging import get_logger

log = get_logger("downloader")
EXPIRED = {401, 403, 404, 410}


def probe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise ProviderError(f"ffprobe rejected file: {out.stderr.strip()[:200]}")
    return json.loads(out.stdout)


def validate_video(path: Path) -> dict:
    """Raises ProviderError (retryable) if the file is not a playable video."""
    if not path.is_file() or path.stat().st_size < 1024:
        raise ProviderError("downloaded file is missing or too small", retryable=True)
    info = probe(path)
    v = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    dur = float(info.get("format", {}).get("duration") or 0)
    if not v or dur < 0.5:
        raise ProviderError("downloaded file has no usable video stream", retryable=True)
    return {"width": v.get("width"), "height": v.get("height"), "duration": dur, "bytes": path.stat().st_size}


def _stream(url: str, part: Path) -> None:
    if not url.startswith("https://"):
        raise ProviderError("refusing non-https download URL")
    with httpx.stream("GET", url, timeout=settings.http_timeout_s * 4, follow_redirects=True) as r:
        if r.status_code in EXPIRED:
            raise ProviderError("download URL expired or forbidden", code="expired", status=r.status_code)
        if r.status_code >= 400:
            raise ProviderError(f"download failed ({r.status_code})", retryable=r.status_code >= 500 or r.status_code == 429)
        expected = int(r.headers.get("content-length", 0) or 0)
        with part.open("wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                f.write(chunk)
    if expected and part.stat().st_size != expected:
        raise ProviderError("truncated download", retryable=True)


def download_clip(provider: VideoProvider, status: StatusResult, dest: Path,
                  refresh: Callable[[], StatusResult]) -> dict:
    """Download to dest atomically. On an expired URL, ask the provider for a fresh one (no re-generation)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".part")
    refreshed = False
    last = None
    for attempt in range(settings.max_retries + 1):
        try:
            if status.download_url.startswith("mock://"):
                provider.fetch_clip(status, part)
            else:
                _stream(status.download_url, part)
            meta = validate_video(part)
            part.replace(dest)
            return meta
        except ProviderError as e:
            last = e
            part.unlink(missing_ok=True)
            if e.code == "expired" and not refreshed:
                log.info("download URL expired; fetching fresh URL from provider")
                status, refreshed = refresh(), True
                continue
            if not e.retryable:
                raise
        except (httpx.TimeoutException, httpx.TransportError, subprocess.SubprocessError) as e:
            last = ProviderError(f"download error: {type(e).__name__}", retryable=True)
            part.unlink(missing_ok=True)
        time.sleep(min(2 ** attempt + random.random(), 30))
    raise last
