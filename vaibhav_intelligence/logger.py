"""Logging configuration with automatic secret/token redaction."""

from __future__ import annotations

import logging
import os
import re
from typing import Pattern

from vaibhav_intelligence.config import LOG_DIR, ensure_dirs

_SECRET_PATTERNS: list[Pattern[str]] = [
    re.compile(r'("private_key"\s*:\s*")[^"]+(")', re.IGNORECASE),
    re.compile(r'("client_secret"\s*:\s*")[^"]+(")', re.IGNORECASE),
    re.compile(r'("refresh_token"\s*:\s*")[^"]+(")', re.IGNORECASE),
    re.compile(r'("access_token"\s*:\s*")[^"]+(")', re.IGNORECASE),
    re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"(AIza[0-9A-Za-z\-_]{20,})"),
    re.compile(r"(sk-[A-Za-z0-9\-_]{16,})"),
    re.compile(r"(ya29\.[A-Za-z0-9\-_]+)"),
    re.compile(r"(ghp_[A-Za-z0-9]{20,})"),
]


def redact_secrets(text: str) -> str:
    """Scrub likely API keys, tokens, and private keys from log text."""
    out = text
    for pat in _SECRET_PATTERNS:
        if pat.groups >= 2:
            out = pat.sub(r"\1[REDACTED]\2", out)
        elif pat.groups == 1:
            out = pat.sub("[REDACTED]", out)
    return out


class RedactingFilter(logging.Filter):
    """Logging filter that strips sensitive values from formatted log messages."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            clean = redact_secrets(msg)
            if clean != msg:
                record.msg = clean
                record.args = ()
        except Exception:
            pass
        return True


def get_logger(name: str = "vaibhav_intelligence", level: int = logging.INFO) -> logging.Logger:
    """Configure and return a redacting console + optional file logger."""
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger

    logger.setLevel(level)
    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    redactor = RedactingFilter()

    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    sh.addFilter(redactor)
    logger.addHandler(sh)

    try:
        ensure_dirs()
        fh = logging.FileHandler(os.path.join(LOG_DIR, "pipeline.log"), encoding="utf-8")
        fh.setFormatter(fmt)
        fh.addFilter(redactor)
        logger.addHandler(fh)
    except OSError:
        pass

    logger.propagate = False
    return logger
