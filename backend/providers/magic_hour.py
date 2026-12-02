"""Magic Hour provider. Endpoints/fields verified against docs.magichour.ai (OpenAPI):
  auth        Authorization: Bearer <key>                 base https://api.magichour.ai
  create      POST /v1/image-to-video  {name,end_seconds,model,resolution,audio,style{prompt},assets{image_file_path}}
              -> {id, credits_charged}; optional Idempotency-Key header (24h)
  status      GET  /v1/video-projects/{id} -> status in draft|queued|rendering|complete|error|canceled,
              downloads[{url,expires_at}], error{message,code}
  upload      POST /v1/files/upload-urls {items:[{type,extension}]} -> items[{upload_url,file_path}], then raw PUT
  auth check  GET  /v1/account (spends no credits)
There is NO aspect-ratio field: output framing follows the input image, so reference images must be 9:16.
No rate limits are documented; 429 is handled generically (Retry-After honoured).
"""
import random
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from providers.base import (AuthError, GenerationRequest, InsufficientCredits, ProviderError,
                            StatusResult, SubmitResult, VideoProvider)
from utils.config import settings
from utils.logging import get_logger

log = get_logger("provider.magic_hour")

IMAGE_EXTS = {"png", "jpg", "jpeg", "jfif", "heic", "heif", "webp", "avif", "jp2", "tiff", "tif", "bmp"}
STATE_MAP = {"draft": "queued", "queued": "queued", "rendering": "processing",
             "complete": "completed", "error": "failed", "canceled": "canceled"}


def _err_body(r: httpx.Response):
    try:
        b = r.json()
        return b.get("code"), str(b.get("message") or r.text[:300])
    except Exception:
        return None, r.text[:300]


class MagicHourProvider(VideoProvider):
    name = "magic_hour"
    requires_reference_images = True

    def __init__(self):
        if not settings.magic_hour_api_key:
            raise AuthError("MAGIC_HOUR_API_KEY is not set")
        self._client = httpx.Client(
            base_url=settings.magic_hour_base_url, timeout=settings.http_timeout_s,
            headers={"Authorization": f"Bearer {settings.magic_hour_api_key}"})

    # ---- HTTP with retries / exponential backoff ------------------------------------
    def _request(self, method, path, **kw) -> dict:
        last = None
        for attempt in range(settings.max_retries + 1):
            delay = None
            try:
                r = self._client.request(method, path, **kw)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last = ProviderError(f"network error: {type(e).__name__}", retryable=True)
            else:
                if r.status_code < 400:
                    return r.json()
                code, msg = _err_body(r)
                log.warning("MagicHour %s %s -> %s %s %s", method, path, r.status_code, code, msg[:200])
                if r.status_code == 401:
                    raise AuthError(f"unauthorized: {msg}", code=code, status=401)
                if r.status_code == 402:
                    raise InsufficientCredits(f"{code or 'payment_required'}: {msg}", code=code, status=402)
                if r.status_code == 429 or r.status_code >= 500:
                    last = ProviderError(f"{r.status_code} {code}: {msg}", retryable=True, code=code, status=r.status_code)
                    ra = r.headers.get("Retry-After")
                    delay = float(ra) if ra and ra.replace(".", "", 1).isdigit() else None
                else:  # 400 / 404 / 422: permanent, never retried
                    raise ProviderError(f"{r.status_code} {code}: {msg}", code=code, status=r.status_code)
            if attempt < settings.max_retries:
                time.sleep(min(delay if delay is not None else 2 ** attempt + random.random(), 60))
        raise last

    # ---- VideoProvider interface ----------------------------------------------------
    def check_connection(self) -> dict:
        a = self._request("GET", "/v1/account")
        return {"ok": True, "tier": a.get("tier"), "credits": a.get("credits")}

    def _local(self, ref, input_dir):
        root = Path(input_dir).resolve()
        path = (root / ref).resolve()
        if root not in path.parents:
            raise ProviderError("local image must live inside the inputs directory")
        if not path.is_file() or path.stat().st_size == 0:
            raise ProviderError(f"reference image not found in inputs: {ref}")
        if path.suffix.lstrip(".").lower() not in IMAGE_EXTS:
            raise ProviderError(f"unsupported image type {path.suffix} (allowed: {sorted(IMAGE_EXTS)})")
        return path

    def validate_image_ref(self, ref: str, input_dir) -> None:
        ref = ref.strip()
        if ref.lower().startswith("http://"):
            raise ProviderError("image URLs must use https")
        if ref.lower().startswith("https://"):
            if Path(urlparse(ref).path).suffix.lstrip(".").lower() not in IMAGE_EXTS:
                raise ProviderError(f"image URL path must end in one of {sorted(IMAGE_EXTS)}")
        else:
            self._local(ref, input_dir)

    def prepare_image(self, ref: str, input_dir) -> str:
        ref = ref.strip()
        self.validate_image_ref(ref, input_dir)
        if ref.lower().startswith("https://"):
            return ref
        path = self._local(ref, input_dir)
        ext = path.suffix.lstrip(".").lower()
        item = self._request("POST", "/v1/files/upload-urls",
                             json={"items": [{"type": "image", "extension": ext}]})["items"][0]
        # raw PUT without the bearer header (matches the official SDK)
        r = httpx.put(item["upload_url"], content=path.read_bytes(), timeout=120)
        if r.status_code >= 400:
            raise ProviderError(f"image upload failed ({r.status_code})", retryable=r.status_code >= 500)
        return item["file_path"]

    def submit(self, req: GenerationRequest, idempotency_key: str) -> SubmitResult:
        body = {"name": req.name or f"scene-{req.scene_number}",
                "end_seconds": float(req.duration_s),
                "model": settings.magic_hour_model,
                "resolution": settings.magic_hour_resolution,
                "audio": settings.magic_hour_audio,
                "style": {"prompt": req.prompt},
                "assets": {"image_file_path": req.image_ref}}
        d = self._request("POST", "/v1/image-to-video", json=body, headers={"Idempotency-Key": idempotency_key})
        return SubmitResult(d["id"], d.get("credits_charged"), d)

    def get_status(self, provider_task_id: str) -> StatusResult:
        d = self._request("GET", f"/v1/video-projects/{provider_task_id}")
        raw_state = d.get("status")
        state = STATE_MAP.get(raw_state)
        if state is None:
            log.warning("unknown Magic Hour status %r; treating as processing", raw_state)
            state = "processing"
        res = StatusResult(state=state, raw={k: d.get(k) for k in ("status", "width", "height", "fps", "credits_charged")})
        if state == "completed":
            dl = d.get("downloads") or []
            if not dl:
                raise ProviderError("completed but no downloads yet", retryable=True)
            res.download_url, res.expires_at = dl[0]["url"], dl[0].get("expires_at")
        if state == "failed":
            e = d.get("error") or {}
            res.error = f"{e.get('code')}: {e.get('message')}"
        return res
