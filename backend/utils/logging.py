"""Logging with automatic secret redaction."""
import logging
import os
import re

_BEARER = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+")
_KEYLIKE = re.compile(r"mhk_[A-Za-z0-9_\-]+")


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        key = os.getenv("MAGIC_HOUR_API_KEY", "")
        if key:
            msg = msg.replace(key, "***")
        msg = _KEYLIKE.sub("***", _BEARER.sub("Bearer ***", msg))
        record.msg, record.args = msg, ()
        return True


def get_logger(name: str) -> logging.Logger:
    log = logging.getLogger(name)
    if not logging.getLogger().handlers:
        logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        for h in logging.getLogger().handlers:
            h.addFilter(RedactFilter())
    # httpx logs full URLs at INFO; signed download URLs are credentials-ish
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return log
