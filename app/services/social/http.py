"""Small HTTP helper shared by the platform clients."""

from __future__ import annotations

import re
from typing import Any

import requests

DEFAULT_TIMEOUT = 30

_TOKEN_PATTERNS = (
    re.compile(r"(access_token=)[^&\s\"']+"),
    re.compile(r"(client_secret=)[^&\s\"']+"),
    re.compile(r"(refresh_token=)[^&\s\"']+"),
    re.compile(r"(Bearer )[A-Za-z0-9._\-]+"),
)


def redact(text: str) -> str:
    """Remove tokens from text before it is logged or shown."""
    for pattern in _TOKEN_PATTERNS:
        text = pattern.sub(r"\1***", text)
    return text


class SocialAPIError(RuntimeError):
    """Raised when a platform API returns an error."""

    def __init__(self, platform: str, message: str, status: int | None = None, payload: Any = None):
        self.platform = platform
        self.status = status
        self.payload = payload
        super().__init__(f"{platform}: {redact(message)}" + (f" (HTTP {status})" if status else ""))


def parse_json(platform: str, response: requests.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        raise SocialAPIError(
            platform, f"non-JSON response: {response.text[:200]}", response.status_code
        ) from None
    if not isinstance(data, dict):
        raise SocialAPIError(platform, "unexpected response shape", response.status_code, data)
    return data
