"""
apkeep subprocess management — streaming terminal, queue, and direct download.
Google Play only.
"""

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import store

DOWNLOADS_DIR = Path(os.environ.get("DOWNLOADS_DIR", "./downloads"))
DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[mGKHF]|\x1b\(B|\r")
PACKAGE_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.]{1,127}$")
DEVICE_RE = re.compile(r"^[a-zA-Z0-9_]+$")
VALID_TOKEN_TYPES = {"aas-token", "auth-token"}
MAX_BUF = 5000


def _sanitize_device(device: str) -> str:
    d = (device or "").strip()
    return d if DEVICE_RE.match(d) else ""

NOT_FOUND_RE = re.compile(
    r"not[_ ]found|does not exist|unavailable|no results?|apk not found|"
    r"could not find|failed to find|app not found|package not found|no match|"
    r"http 404|status.*404|404.*status",
    re.I,
)
SUCCESS_RE = re.compile(r"download|saved|wrote|\.apk|progress|\d+%", re.I)
ERROR_RE = re.compile(r"\berror\b|\bfailed\b|exception|panic", re.I)

# ── shared streaming state ────────────────────────────────────────────────────
_proc: "subprocess.Popen | None" = None
_buffer: list[str] = []
_lock = threading.Lock()
_start_time: float = 0.0
_last_cmd: str = ""

# ── queue state ───────────────────────────────────────────────────────────────
_queue: list[dict] = []
_queue_lock = threading.Lock()
_queue_active = False

# ── per-package download mutex ─────────────────────────────────────────────────
_dl_locks: dict[str, threading.Lock] = {}
_dl_locks_lock = threading.Lock()


def apkeep_version() -> str:
    try:
        r = subprocess.run(["apkeep", "--version"], capture_output=True, text=True, timeout=5)
        first = (r.stdout or r.stderr or "").strip().splitlines()[0]
        return first if first else "installed"
    except Exception:
        return "not found"


def running() -> bool:
    return _proc is not None and _proc.poll() is None


def list_apks() -> list[dict]:
    files = []
    for f in sorted(DOWNLOADS_DIR.glob("**/*.apk"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            st = f.stat()
            files.append({
                "name": f.name,
                "path": str(f.relative_to(DOWNLOADS_DIR)),
                "size": st.st_size,
                "modified": int(st.st_mtime),
            })
        except Exception:
            pass
    return files


def get_output(since: int = 0) -> dict:
    with _lock:
        lines = _buffer[since:]
        total = len(_buffer)
    return {"lines": lines, "total": total, "running": running()}


def _append(line: str) -> None:
    line = ANSI_RE.sub("", line)
    with _lock:
        _buffer.append(line)
        if len(_buffer) > MAX_BUF:
            _buffer.pop(0)


def _read_loop(proc: "subprocess.Popen") -> None:
    try:
        for raw in iter(proc.stdout.readline, b""):  # type: ignore[arg-type]
            _append(raw.decode("utf-8", errors="replace").rstrip("\n\r"))
    except Exception:
        pass
    elapsed = round(time.time() - _start_time, 1)
    _append(f"\n[Done — {elapsed}s]")
    global _proc
    _proc = None


def _resolve_creds() -> tuple[str, str, str, "str | None"]:
    cfg = store.get()
    email = cfg.get("email", "").strip()
    token = cfg.get("token", "").strip()
    token_type = cfg.get("token_type", "aas-token").strip()
    if not email or not token:
        return "", "", "", "no credentials configured — call POST /config first"
    if token_type not in VALID_TOKEN_TYPES:
        return "", "", "", "invalid saved token_type; must be aas-token or auth-token"
    return email, token, token_type, None


def build_download_cmd(body: dict) -> tuple[list[str], list[str], "str | None"]:
    package = (body.get("package") or "").strip()
    version = (body.get("version") or "").strip()
    device = _sanitize_device(body.get("device"))

    email, token, token_type, err = _resolve_creds()
    if err:
        return [], [], err

    if not package:
        return [], [], "package is required"
    if not PACKAGE_RE.match(package):
        return [], [], "invalid package name (use reverse-domain notation)"

    pkg_arg = f"{package}@{version}" if version else package
    cmd = ["apkeep", "-a", pkg_arg, "-d", "google-play"]
    redacted = ["apkeep", "-a", pkg_arg, "-d", "google-play"]

    cmd += ["-e", email, f"--{token_type}", token]
    redacted += ["-e", "***", f"--{token_type}", "***"]

    if device:
        cmd += ["-o", f"device={device}"]
        redacted += ["-o", f"device={device}"]

    cmd.append(str(DOWNLOADS_DIR))
    redacted.append(str(DOWNLOADS_DIR))
    return cmd, redacted, None


def build_list_cmd(body: dict) -> tuple[list[str], list[str], "str | None"]:
    package = (body.get("package") or "").strip()

    email, token, token_type, err = _resolve_creds()
    if err:
        return [], [], err

    if not package or not PACKAGE_RE.match(package):
        return [], [], "valid package required"

    cmd = ["apkeep", "-a", package, "-d", "google-play",
           "-e", email, f"--{token_type}", token, "-l", str(DOWNLOADS_DIR)]
    redacted = ["apkeep", "-a", package, "-d", "google-play",
                "-e", "***", f"--{token_type}", "***", "-l", str(DOWNLOADS_DIR)]
    return cmd, redacted, None


def spawn(cmd: list[str], redacted: list[str]) -> None:
    global _proc, _buffer, _start_time, _last_cmd

    if running():
        try:
            _proc.kill()  # type: ignore[union-attr]
        except Exception:
            pass
        _proc = None

    with _lock:
        _buffer = []

    _last_cmd = " ".join(redacted)
    _start_time = time.time()
    _append(f"$ {_last_cmd}")
    _append("")

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env={**os.environ, "TERM": "dumb", "NO_COLOR": "1"},
    )
    _proc = proc
    threading.Thread(target=_read_loop, args=(proc,), daemon=True).start()


def stop() -> None:
    global _proc
    if running():
        try:
            _proc.kill()  # type: ignore[union-attr]
        except Exception:
            pass
        _proc = None
        _append("\n[Stopped by user]")


def _extract_error_line(lines: list[str]) -> str:
    for line in reversed(lines):
        if re.search(r"error|failed|not found|unavailable", line, re.I):
            return line.strip()[:200]
    return lines[-1].strip()[:200] if lines else ""


def _queue_worker(options: dict) -> None:
    global _queue_active
    try:
        for item in _queue:
            if item["status"] != "pending":
                continue
            item["status"] = "running"
            cmd, redacted, err = build_download_cmd({**options, "package": item["pkg"]})
            if err:
                item["status"] = "error"
                item["error"] = err
                continue
            with _lock:
                buf_start = len(_buffer)
            spawn(cmd, redacted)
            while running():
                time.sleep(0.5)
            time.sleep(0.3)
            with _lock:
                segment = _buffer[buf_start:]
            out = "\n".join(segment)
            if NOT_FOUND_RE.search(out):
                item["status"] = "not_found"
                item["error"] = _extract_error_line(segment)
            elif ERROR_RE.search(out) and not SUCCESS_RE.search(out):
                item["status"] = "error"
                item["error"] = _extract_error_line(segment)
            else:
                item["status"] = "done"
    finally:
        _queue_active = False


def start_bulk(packages: list[str], options: dict) -> dict:
    global _queue, _queue_active

    if _queue_active:
        return {"error": "Queue already running. Stop it first."}

    valid, skipped = [], []
    for p in packages:
        p = str(p).strip()
        if PACKAGE_RE.match(p):
            valid.append(p)
        else:
            skipped.append(p)

    if not valid:
        return {"error": "No valid package IDs found in list"}

    with _queue_lock:
        _queue = [{"pkg": p, "status": "pending", "error": ""} for p in valid]
        _queue_active = True

    threading.Thread(target=_queue_worker, args=(options,), daemon=True).start()
    return {"success": True, "queued": len(valid), "skipped": skipped}


def queue_stop() -> None:
    global _queue_active
    stop()
    _queue_active = False
    with _queue_lock:
        for item in _queue:
            if item["status"] in ("pending", "running"):
                item["status"] = "error"
                item["error"] = "Stopped by user"


def queue_clear() -> "str | None":
    global _queue
    if _queue_active:
        return "Cannot clear while queue is running"
    with _queue_lock:
        _queue = []
    return None


def queue_status() -> dict:
    with _queue_lock:
        items = [dict(i) for i in _queue]
    done = sum(1 for i in items if i["status"] in ("done", "not_found", "error"))
    return {"active": _queue_active, "items": items, "done": done, "total": len(items)}


def direct_download(package: str, email: str, token: str,
                    token_type: str = "aas-token", device: str = "") -> tuple["Path | None", "str | None"]:
    """
    Synchronously download a Google Play APK.
    Caches result in DOWNLOADS_DIR. Returns (apk_path, error_message).
    """
    if not email or not token:
        return None, (
            "No Google Play credentials provided. "
            "Configure them via POST /config or supply email + token in the request."
        )

    # Return cached APK if already present
    candidates = sorted(
        DOWNLOADS_DIR.glob(f"{package}*.apk"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if candidates:
        return candidates[0], None

    # Per-package lock to avoid duplicate concurrent downloads
    with _dl_locks_lock:
        if package not in _dl_locks:
            _dl_locks[package] = threading.Lock()
        pkg_lock = _dl_locks[package]

    with pkg_lock:
        # Re-check after acquiring lock
        candidates = sorted(
            DOWNLOADS_DIR.glob(f"{package}*.apk"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if candidates:
            return candidates[0], None

        with tempfile.TemporaryDirectory() as tmpdir:
            sanitized_device = _sanitize_device(device)
            cmd = [
                "apkeep", "-a", package, "-d", "google-play",
                "-e", email, f"--{token_type}", token,
                tmpdir,
            ]
            if sanitized_device:
                cmd += ["-o", f"device={sanitized_device}"]

            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            except subprocess.TimeoutExpired:
                return None, (
                    "Download timed out (5 minutes). "
                    "The APK may be too large or Google Play is throttling."
                )
            except FileNotFoundError:
                return None, "apkeep binary not found. Install it or rebuild the Docker image."

            output = (r.stdout or "") + (r.stderr or "")
            apks = list(Path(tmpdir).glob("**/*.apk"))

            if not apks:
                if re.search(r"Invalid payload|Could not log in|log in to Google", output, re.I):
                    return None, (
                        "Google Play authentication failed. "
                        "Your token may have expired — re-configure credentials."
                    )
                if re.search(r"not[_ ]found|does not exist|unavailable|http 404", output, re.I):
                    return None, (
                        f"Package '{package}' not found on Google Play. "
                        "Verify the package ID and regional availability."
                    )
                if re.search(r"NeedsBrowser|NEED_TOKEN|BadAuthentication", output, re.I):
                    return None, (
                        "Google requires additional verification. "
                        "Use an AAS token obtained via the EmbeddedSetup method."
                    )
                snippet = output.strip()[:400] or "(no output)"
                return None, f"apkeep completed but produced no APK.\nOutput: {snippet}"

            dest = DOWNLOADS_DIR / apks[0].name
            shutil.move(str(apks[0]), str(dest))
            return dest, None
