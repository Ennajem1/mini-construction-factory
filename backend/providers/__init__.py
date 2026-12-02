from providers.base import VideoProvider
from utils.config import settings

_CACHE = {}


def get_provider(name: str | None = None) -> VideoProvider:
    name = (name or settings.video_provider).lower()
    if name in _CACHE:
        return _CACHE[name]
    if name == "magic_hour":
        from providers.magic_hour import MagicHourProvider
        p = MagicHourProvider()
    elif name == "mock":
        from providers.mock_provider import MockVideoProvider
        p = MockVideoProvider()
    else:
        raise ValueError(f"unknown VIDEO_PROVIDER '{name}' (available: magic_hour, mock)")
    _CACHE[name] = p
    return p
