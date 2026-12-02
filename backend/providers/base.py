"""Provider-agnostic interface. New generators (Kling, ...) implement VideoProvider only."""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional


class ProviderError(Exception):
    """retryable=False means permanent (bad request/auth/credits): never retried automatically."""
    def __init__(self, message, *, retryable=False, code=None, status=None):
        super().__init__(message)
        self.retryable, self.code, self.status = retryable, code, status


class AuthError(ProviderError):
    pass


class InsufficientCredits(ProviderError):
    pass


@dataclass
class GenerationRequest:
    scene_number: int
    prompt: str
    image_ref: Optional[str]      # provider-ready reference (URL or uploaded file path)
    duration_s: int
    name: str = ""


@dataclass
class SubmitResult:
    provider_task_id: str
    estimated_cost: Optional[int] = None
    raw: dict = field(default_factory=dict)


@dataclass
class StatusResult:
    state: str                    # queued | processing | completed | failed | canceled
    download_url: Optional[str] = None
    expires_at: Optional[str] = None
    error: Optional[str] = None
    raw: dict = field(default_factory=dict)


class VideoProvider(ABC):
    name = "base"
    requires_reference_images = True
    download_needs_auth = False

    @abstractmethod
    def check_connection(self) -> dict: ...

    def validate_image_ref(self, ref: str, input_dir) -> None:
        """Side-effect-free check; raise ProviderError describing the problem."""

    @abstractmethod
    def prepare_image(self, ref: str, input_dir) -> str:
        """Turn a user-supplied URL / local path into something submit() accepts (may upload)."""

    @abstractmethod
    def submit(self, req: GenerationRequest, idempotency_key: str) -> SubmitResult: ...

    @abstractmethod
    def get_status(self, provider_task_id: str) -> StatusResult: ...

    def fetch_clip(self, status: StatusResult, dest) -> None:
        """Providers that don't serve a plain URL (e.g. the mock) can override."""
        raise NotImplementedError
