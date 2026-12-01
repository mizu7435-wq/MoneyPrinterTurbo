"""Where tokens and settings live.

Everything is stored in ``<storage>/social/config.json`` (``storage/`` is
gitignored) with owner-only permissions. Environment variables override the
file, which is how an ephemeral environment such as a cloud agent session can
be given access without writing secrets to disk:

=================================  ==========================================
``SOCIAL_IG_APP_ID``               Instagram app ID (Meta app dashboard)
``SOCIAL_IG_APP_SECRET``           Instagram app secret
``SOCIAL_IG_REDIRECT_URI``         OAuth redirect URI registered in the app
``SOCIAL_IG_ACCESS_TOKEN``         Long-lived Instagram user token
``SOCIAL_IG_USER_ID``              Instagram professional account ID
``SOCIAL_TIKTOK_CLIENT_KEY``       TikTok client key
``SOCIAL_TIKTOK_CLIENT_SECRET``    TikTok client secret
``SOCIAL_TIKTOK_REDIRECT_URI``     OAuth redirect URI registered in the app
``SOCIAL_TIKTOK_ACCESS_TOKEN``     TikTok user access token (24 h)
``SOCIAL_TIKTOK_REFRESH_TOKEN``    TikTok refresh token (365 days)
``SOCIAL_DATA_DIR``                Override the data directory
=================================  ==========================================
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

_ENV_MAP = {
    "instagram": {
        "app_id": "SOCIAL_IG_APP_ID",
        "app_secret": "SOCIAL_IG_APP_SECRET",
        "redirect_uri": "SOCIAL_IG_REDIRECT_URI",
        "access_token": "SOCIAL_IG_ACCESS_TOKEN",
        "user_id": "SOCIAL_IG_USER_ID",
    },
    "tiktok": {
        "client_key": "SOCIAL_TIKTOK_CLIENT_KEY",
        "client_secret": "SOCIAL_TIKTOK_CLIENT_SECRET",
        "redirect_uri": "SOCIAL_TIKTOK_REDIRECT_URI",
        "access_token": "SOCIAL_TIKTOK_ACCESS_TOKEN",
        "refresh_token": "SOCIAL_TIKTOK_REFRESH_TOKEN",
    },
}

_SECRET_KEYS = {"app_secret", "client_secret", "access_token", "refresh_token"}
_lock = threading.RLock()


def data_dir() -> Path:
    override = os.environ.get("SOCIAL_DATA_DIR", "").strip()
    if override:
        path = Path(override).expanduser()
    else:
        from app import paths

        path = paths.storage_root() / "social"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _config_path() -> Path:
    return data_dir() / "config.json"


def load_all() -> dict:
    path = _config_path()
    if not path.is_file():
        return {}
    with _lock, open(path, encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def load(section: str) -> dict:
    """Return a section with environment overrides applied."""
    values = dict(load_all().get(section, {}))
    for key, env_name in _ENV_MAP.get(section, {}).items():
        env_value = os.environ.get(env_name, "").strip()
        if env_value:
            values[key] = env_value
    return values


def save(section: str, updates: dict) -> None:
    """Merge ``updates`` into a section and write the file atomically (0600)."""
    with _lock:
        data = load_all()
        current = dict(data.get(section, {}))
        current.update(updates)
        data[section] = current
        path = _config_path()
        fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".json", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, sort_keys=True)
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


def masked(section: str) -> dict:
    """A section that is safe to print: secrets are reduced to set / not set."""
    out = {}
    for key, value in load(section).items():
        out[key] = ("set" if value else "") if key in _SECRET_KEYS else value
    return out
