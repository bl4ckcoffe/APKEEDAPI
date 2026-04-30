"""
APKeepAPI — FastAPI service wrapping the apkeep CLI for Google Play only.

Persistent config stored in DATA_DIR/config.json (survives restarts).
Auto-generated docs available at /docs (Swagger) and /redoc.

Quick start:
    pip install -r requirements.txt
    uvicorn main:app --host 0.0.0.0 --port 8090 --reload

Docker:
    docker compose up -d
"""

import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse

import auth
import downloader
import store
from models import (
    BulkDownloadIn,
    ConfigIn,
    DownloadIn,
    ExchangeEmbeddedIn,
    ExchangeOAuthIn,
    GenerateTokenIn,
    ListVersionsIn,
)

SAFE_FILENAME_RE = re.compile(r"^[a-zA-Z0-9._\-]+$")
PACKAGE_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.]{1,127}$")


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.load()  # restore config from disk on startup
    downloader.DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(
    title="APKeepAPI",
    description=(
        "APK downloader API powered by **apkeep** CLI.\n\n"
        "**Google Play only.** Configure default credentials via `POST /config` — "
        "they are saved to disk and persist across restarts."
    ),
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)


# ── helpers ───────────────────────────────────────────────────────────────────

def _ensure_credentials() -> None:
    """Raise 412 if no credentials are saved in config."""
    cfg = store.get()
    if not cfg.get("email") or not cfg.get("token"):
        raise HTTPException(
            status_code=412,
            detail="No Google Play credentials configured. Save them via POST /config first.",
        )


# ── health ────────────────────────────────────────────────────────────────────

@app.get("/", tags=["Health"])
def root() -> dict:
    """Service info and health check."""
    apks = downloader.list_apks()
    return {
        "service": "APKeepAPI",
        "version": "1.0.0",
        "apkeep_version": downloader.apkeep_version(),
        "running": downloader.running(),
        "downloads_count": len(apks),
        "downloads_bytes": sum(f["size"] for f in apks),
        "config_saved": store.get().get("email") != "",
    }


@app.get("/status", tags=["Health"])
def status() -> dict:
    """Detailed status — apkeep version, running state, disk usage."""
    apks = downloader.list_apks()
    return {
        "running": downloader.running(),
        "apkeep_version": downloader.apkeep_version(),
        "downloads_count": len(apks),
        "downloads_bytes": sum(f["size"] for f in apks),
    }


# ── config ────────────────────────────────────────────────────────────────────

@app.get("/config", tags=["Configuration"], summary="Get saved credentials (token masked)")
def get_config() -> dict:
    """
    Returns the currently saved default credentials.
    The token is masked for security — only the prefix and suffix are shown.
    """
    c = store.get()
    return {
        "configured": bool(c["email"] and c["token"]),
        "email": c["email"],
        "token_masked": store.mask_token(c["token"]),
        "token_type": c["token_type"],
        "device": c["device"],
    }


@app.post("/config", tags=["Configuration"], summary="Save default Google Play credentials")
def set_config(body: ConfigIn) -> dict:
    """
    Save default credentials to disk.
    These are used automatically by all download endpoints so you don't need
    to supply credentials on every request.

    - **email**: Google account email
    - **token**: AAS token (`aas_et/…`) or auth token (`ya29.…`)
    - **token_type**: `aas-token` (recommended) or `auth-token`
    - **device**: optional device profile (e.g. `panther` for Pixel 7)
    """
    store.set_credentials(body.email, body.token, body.token_type, body.device)
    return {
        "success": True,
        "email": body.email,
        "token_masked": store.mask_token(body.token),
        "token_type": body.token_type,
        "device": body.device,
        "message": "Credentials saved to disk and will persist across restarts.",
    }


@app.delete("/config", tags=["Configuration"], summary="Clear saved credentials")
def delete_config() -> dict:
    """Remove saved credentials from disk."""
    store.clear()
    return {"success": True, "message": "Credentials cleared."}


# ── token generation ──────────────────────────────────────────────────────────

@app.post("/generate-token", tags=["Authentication"],
          summary="Email + Password → AAS Token (via gpapi)",
          include_in_schema=False)
def generate_token(body: GenerateTokenIn) -> dict:
    """
    Authenticate with Google Play via **gpapi** and return an AAS token + GSF ID.

    For accounts with 2FA, use an **app-specific password** from
    `myaccount.google.com/apppasswords`.

    The returned `aas_token` can be saved via `POST /config`.
    """
    result = auth.generate_token(body.email, body.password, body.device)
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.post("/exchange-oauth", tags=["Authentication"],
          summary="ya29.* or oauth2_4/* → AAS master token",
          include_in_schema=False)
def exchange_oauth(body: ExchangeOAuthIn) -> dict:
    """
    Exchange an OAuth token for a long-lived AAS master token (`aas_et/…`).

    Accepted token formats:
    - `ya29.*` — OAuth2 access token
    - `oauth2_4/*` — EmbeddedSetup cookie token

    Uses GHunt's `android_master_auth` technique
    (`POST android.googleapis.com/auth` with `droidguard_results=dummy123`).
    """
    token = body.oauthToken.strip()
    if not (token.startswith("ya29.") or token.startswith("oauth2_4/")):
        raise HTTPException(
            status_code=400,
            detail="oauthToken must be a ya29.* access token or oauth2_4/* EmbeddedSetup token",
        )
    result = auth.exchange_oauth_token(body.email, token)
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.post("/exchange-embedded", tags=["Authentication"],
          summary="oauth2_4/* EmbeddedSetup token → AAS master token")
def exchange_embedded(body: ExchangeEmbeddedIn) -> dict:
    """
    Exchange an `oauth2_4/*` cookie from `accounts.google.com/EmbeddedSetup`
    for a long-lived AAS master token.

    **How to obtain the token:**
    1. Open Chrome → DevTools (F12)
    2. Navigate to `accounts.google.com/EmbeddedSetup` and sign in
    3. DevTools → Application → Cookies → accounts.google.com
    4. Copy the value of `oauth_token` (starts with `oauth2_4/`)
    """
    token = body.embeddedToken.strip()
    result = auth.exchange_embedded_token(body.email, token)
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


# ── streaming download (terminal) ─────────────────────────────────────────────

@app.post("/download", tags=["Download"], summary="Trigger async APK download")
def download(body: DownloadIn) -> dict:
    """
    Start an APK download from Google Play in the background.
    Output streams via `GET /output`.

    Only `package` is required. Credentials are read from saved config (`POST /config`).
    """
    if downloader._queue_active:
        raise HTTPException(status_code=409, detail="Bulk queue is running. Stop it first.")

    _ensure_credentials()

    body_dict = body.model_dump()
    cmd, redacted, err = downloader.build_download_cmd(body_dict)
    if err:
        raise HTTPException(status_code=400, detail=err)

    downloader.spawn(cmd, redacted)
    return {"success": True, "message": "Download started. Poll GET /output for progress."}


@app.get("/output", tags=["Download"], summary="Get terminal output since line N")
def output(since: int = Query(default=0, ge=0)) -> dict:
    """
    Returns new output lines since the given index.
    Poll this endpoint at ~500ms intervals while `running` is true.

    - **since**: line index to start from (use `total` from previous response)
    """
    return downloader.get_output(since)


@app.post("/stop", tags=["Download"], summary="Stop current download")
def stop_download() -> dict:
    """Kill the currently running apkeep process."""
    downloader.stop()
    return {"success": True}


@app.post("/list-versions", tags=["Download"], summary="List available versions on Google Play")
def list_versions(body: ListVersionsIn) -> dict:
    """
    List available APK versions for a package on Google Play.
    Output streams via `GET /output`.
    """
    _ensure_credentials()
    body_dict = body.model_dump()
    cmd, redacted, err = downloader.build_list_cmd(body_dict)
    if err:
        raise HTTPException(status_code=400, detail=err)
    downloader.spawn(cmd, redacted)
    return {"success": True, "message": "Listing started. Poll GET /output for results."}


# ── direct download ────────────────────────────────────────────────────────────

@app.get(
    "/dl/{packageid}",
    tags=["Direct Download"],
    summary="Download APK from Google Play → binary blob (Save As)",
    responses={
        200: {"content": {"application/vnd.android.package-archive": {}}, "description": "APK binary"},
        400: {"description": "Invalid package ID"},
        401: {"description": "Authentication failed or token expired"},
        404: {"description": "Package not found on Google Play"},
        412: {"description": "No credentials configured — call POST /config first"},
        504: {"description": "Download timed out"},
    },
)
def direct_download(
    packageid: str,
    device: str = Query(default="", description="Device profile override"),
    force: bool = Query(default=False, description="Re-download even if cached"),
):
    """
    **One-shot direct download** from Google Play.

    Downloads the APK synchronously, waits for apkeep to finish (up to 5 min),
    and returns the binary file with `Content-Disposition: attachment` ready for
    browser Save As.

    Credentials are taken from saved config (`POST /config`).

    **Caching:** if the APK is already in `/downloads`, it is returned immediately
    without re-downloading. Use `?force=true` to bypass the cache.

    **Error codes:**
    - `412` → no credentials configured
    - `401` → token expired / auth failed
    - `404` → package not found on Google Play
    - `504` → download timed out (APK too large or Play throttling)
    """
    if not PACKAGE_RE.match(packageid):
        raise HTTPException(
            status_code=400,
            detail="Invalid package ID. Use reverse-domain format (e.g. com.example.app).",
        )

    cfg = store.get()
    resolved_email = cfg.get("email", "")
    resolved_token = cfg.get("token", "")
    resolved_type = cfg.get("token_type", "aas-token")
    resolved_device = downloader._sanitize_device(device) or downloader._sanitize_device(cfg.get("device", ""))

    if not resolved_email or not resolved_token:
        raise HTTPException(
            status_code=412,
            detail=(
                "No Google Play credentials available. "
                "Save them via POST /config first."
            ),
        )

    # Bust cache if force=true
    if force:
        for cached in downloader.DOWNLOADS_DIR.glob(f"{packageid}*.apk"):
            try:
                cached.unlink()
            except Exception:
                pass

    apk_path, err = downloader.direct_download(
        packageid, resolved_email, resolved_token, resolved_type, resolved_device
    )

    if err:
        if "not found" in err.lower():
            code = 404
        elif "authentication failed" in err.lower() or "expired" in err.lower() or "verification" in err.lower():
            code = 401
        elif "not configured" in err.lower() or "no credentials" in err.lower():
            code = 412
        elif "timed out" in err.lower():
            code = 504
        else:
            code = 502
        raise HTTPException(status_code=code, detail=err)

    return FileResponse(
        path=str(apk_path),
        media_type="application/vnd.android.package-archive",
        filename=f"{packageid}.apk",
    )


# ── bulk download queue ───────────────────────────────────────────────────────

@app.post("/bulk-download", tags=["Bulk Queue"], summary="Queue multiple packages for download")
def bulk_download(body: BulkDownloadIn) -> dict:
    """
    Queue up to **200 packages** for sequential download from Google Play.
    Monitor progress via `GET /queue-status`.

    Invalid entries are skipped and reported in the `skipped` list.
    """
    if len(body.packages) > 200:
        raise HTTPException(status_code=400, detail="max 200 packages per batch")

    _ensure_credentials()

    options = body.model_dump()
    options.pop("packages")
    result = downloader.start_bulk(body.packages, options)

    if result.get("error"):
        raise HTTPException(status_code=409, detail=result["error"])
    return result


@app.get("/queue-status", tags=["Bulk Queue"], summary="Get queue progress")
def queue_status() -> dict:
    """Returns current queue state — active, items, done/total counts."""
    return downloader.queue_status()


@app.post("/queue-stop", tags=["Bulk Queue"], summary="Stop running queue")
def queue_stop() -> dict:
    """Kill the current download and mark remaining items as stopped."""
    downloader.queue_stop()
    return {"success": True}


@app.post("/queue-clear", tags=["Bulk Queue"], summary="Clear finished queue")
def queue_clear() -> dict:
    """Remove all items from the queue. Only allowed when queue is not running."""
    err = downloader.queue_clear()
    if err:
        raise HTTPException(status_code=409, detail=err)
    return {"success": True}


# ── files ─────────────────────────────────────────────────────────────────────

@app.get("/files", tags=["Files"], summary="List downloaded APKs")
def list_files() -> dict:
    """Returns all APK files in the downloads directory with name, size, and modification time."""
    return {"files": downloader.list_apks()}


@app.get("/files/{filename}", tags=["Files"], summary="Download a specific APK")
def get_file(filename: str) -> FileResponse:
    """Stream a downloaded APK binary. Triggers Save As in the browser."""
    if not SAFE_FILENAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="Invalid filename")
    fpath = downloader.DOWNLOADS_DIR / filename
    if not fpath.exists() or not fpath.is_file():
        raise HTTPException(status_code=404, detail=f"File not found: {filename}")
    return FileResponse(
        path=str(fpath),
        media_type="application/vnd.android.package-archive",
        filename=filename,
    )


@app.delete("/files/{filename}", tags=["Files"], summary="Delete a downloaded APK")
def delete_file(filename: str) -> dict:
    """Permanently delete a file from the downloads directory."""
    if not SAFE_FILENAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="Invalid filename")
    fpath = downloader.DOWNLOADS_DIR / filename
    if not fpath.exists():
        raise HTTPException(status_code=404, detail=f"File not found: {filename}")
    try:
        fpath.unlink()
        return {"success": True, "deleted": filename}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
