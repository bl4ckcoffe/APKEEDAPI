"""
Persistent configuration store.
Config is saved to DATA_DIR/config.json and survives service restarts.
"""

import json
import os
import threading
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", "./data"))
CONFIG_FILE = DATA_DIR / "config.json"

_DEFAULTS: dict = {
    "email": "",
    "token": "",
    "token_type": "aas-token",
    "device": "",
}

_config: dict = dict(_DEFAULTS)
_lock = threading.Lock()


def _ensure_data_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def load() -> None:
    """Load config from disk on startup. Safe to call if file does not exist."""
    global _config
    _ensure_data_dir()
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, encoding="utf-8") as f:
                saved = json.load(f)
            with _lock:
                for k in _DEFAULTS:
                    if k in saved:
                        _config[k] = saved[k]
        except Exception:
            pass  # corrupt file — keep defaults


def _save() -> None:
    """Persist current config to disk. Must be called with _lock held."""
    _ensure_data_dir()
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(_config, f, indent=2)


def get() -> dict:
    with _lock:
        return dict(_config)


def set_credentials(email: str, token: str, token_type: str, device: str) -> None:
    with _lock:
        _config["email"] = email.strip()
        _config["token"] = token.strip()
        _config["token_type"] = token_type.strip()
        _config["device"] = device.strip()
        _save()


def clear() -> None:
    with _lock:
        _config.update(dict(_DEFAULTS))
        _save()


def mask_token(token: str) -> str:
    if not token:
        return ""
    if len(token) > 14:
        return f"{token[:8]}…{token[-4:]}"
    return "***"
