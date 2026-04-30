"""
Google Android auth — token exchange via android.googleapis.com/auth.
Mirrors GHunt's android_master_auth() approach.
"""

import re
import socket
import subprocess
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request

_GOOGLE_AUTH_URL = "https://android.googleapis.com/auth"
_CALLER_SIG = "38918a453d07199354f8b19af05ec6562ced5788"

_GOOGLE_ERROR_HINTS: dict[str, str] = {
    "NeedsBrowser": (
        "Google requires browser verification. "
        "Use an oauth2_4/* token from accounts.google.com/EmbeddedSetup."
    ),
    "BadAuthentication": "Invalid credentials. The token may be expired or revoked.",
    "TokenExpired": "The token has expired. Obtain a fresh one.",
    "CheckEmail": "Google flagged the account. Check your email for a security notice.",
    "InvalidSecondFactor": "2FA challenge failed.",
    "ServiceUnavailable": "Google auth service is temporarily unavailable. Retry in a moment.",
    "DeviceManagementRequiredOrSyncDisabled": (
        "Account requires device management. Use a standard Google account."
    ),
}


def _parse_google_auth_response(body: str) -> dict:
    result: dict = {}
    for line in body.strip().splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            result[k.strip()] = v.strip()
    return result


def _android_auth_post(params: dict, timeout: int = 20) -> dict:
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(
        _GOOGLE_AUTH_URL,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return _parse_google_auth_response(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        parsed = _parse_google_auth_response(raw)
        parsed["_http_status"] = exc.code
        return parsed


def _format_google_error(resp: dict) -> str:
    code = resp.get("Error") or resp.get("error") or "UnknownError"
    hint = _GOOGLE_ERROR_HINTS.get(code, "")
    msg = f"Google auth error: {code}"
    if hint:
        msg += f" — {hint}"
    if resp.get("_http_status"):
        msg += f" (HTTP {resp['_http_status']})"
    return msg


def android_master_auth(oauth_token: str) -> dict:
    """
    Exchange an oauth_token (oauth2_4/* or ya29.*) for a master/AAS token
    using GHunt's proven approach (POST android.googleapis.com/auth).
    Returns dict with master_token, email, etc. — or an 'error' key.
    """
    params = {
        "Token": oauth_token,
        "service": "ac2dm",
        "get_accountid": 1,
        "ACCESS_TOKEN": 1,
        "add_account": 1,
        "callerSig": _CALLER_SIG,
        "droidguard_results": "dummy123",
    }
    try:
        resp = _android_auth_post(params)
    except OSError as exc:
        return {"error": f"Network error: {exc}"}
    except Exception as exc:
        return {"error": str(exc)}

    master_token = resp.get("Token", "")
    if not master_token:
        return {"error": _format_google_error(resp)}

    return {
        "success": True,
        "master_token": master_token,
        "email": resp.get("Email", ""),
        "services": (resp.get("services") or "").split(","),
        "first_name": resp.get("firstName", ""),
        "last_name": resp.get("lastName", ""),
    }


def exchange_oauth_token(email: str, oauth_token: str) -> dict:
    """
    Exchange ya29.* or oauth2_4/* for an AAS master token.
    Falls back to apkeep CLI --oauth-token for ya29.* if direct exchange fails.
    """
    result = android_master_auth(oauth_token)
    if result.get("success"):
        return {
            "success": True,
            "aas_token": result["master_token"],
            "method": "ghunt-android-master-auth",
            "email": result.get("email", ""),
        }

    if not oauth_token.startswith("ya29."):
        return {"error": result.get("error", "Unknown error")}

    direct_error = result.get("error", "")
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            r = subprocess.run(
                ["apkeep", "-e", email, "--oauth-token", oauth_token, tmpdir],
                capture_output=True, text=True, timeout=30,
            )
            output = (r.stdout or "") + (r.stderr or "")
            aas_match = re.search(r"aas_et/[A-Za-z0-9_/\-+=.]{10,}", output)
            if aas_match:
                return {
                    "success": True,
                    "aas_token": aas_match.group(0).strip(),
                    "method": "apkeep-cli-fallback",
                }
            if r.returncode != 0:
                return {"error": f"Direct exchange failed ({direct_error}). apkeep CLI: {output[:300]}"}
            return {"error": f"Direct exchange failed ({direct_error}). No AAS token in output: {output[:200]}"}
    except subprocess.TimeoutExpired:
        return {"error": f"Direct exchange failed ({direct_error}). apkeep CLI timed out (30s)."}
    except FileNotFoundError:
        return {"error": f"Exchange failed ({direct_error}). apkeep CLI not found."}
    except Exception as exc:
        return {"error": f"Direct exchange failed ({direct_error}). Fallback error: {exc}"}


def exchange_embedded_token(email: str, embedded_token: str) -> dict:
    if not embedded_token.startswith("oauth2_4/"):
        return {
            "error": (
                "embeddedToken must start with 'oauth2_4/' — obtain from "
                "accounts.google.com/EmbeddedSetup → DevTools → Cookies → oauth_token"
            )
        }
    return exchange_oauth_token(email, embedded_token)


def generate_token(email: str, password: str, device: str = "hero2lte") -> dict:
    """Authenticate via gpapi and return AAS token + GSF ID."""
    try:
        from gpapi.googleplay import GooglePlayAPI  # type: ignore
    except ImportError:
        return {"error": "gpapi library not installed. Run: pip install gpapi"}

    result: dict = {}

    def _do_login() -> None:
        try:
            socket.setdefaulttimeout(30)
            api = GooglePlayAPI(locale="en_US", timezone="UTC", device_codename=device)
            api.login(email=email, password=password)
            aas_token = api.authSubToken or ""
            gsf_id = str(api.gsfId) if api.gsfId else ""
            if not aas_token:
                result["error"] = (
                    "Authentication succeeded but no token returned. "
                    "Try an app-specific password."
                )
            else:
                result["success"] = True
                result["aas_token"] = aas_token
                result["gsfId"] = gsf_id
        except Exception as exc:
            msg = str(exc)
            if "NeedsBrowser" in msg or "NEED_TOKEN" in msg:
                result["error"] = (
                    "Google requires browser-based login. "
                    "Use an app-specific password from myaccount.google.com/apppasswords"
                )
            elif "BadAuthentication" in msg:
                result["error"] = "Invalid email or password."
            else:
                result["error"] = f"Authentication failed: {msg}"

    t = threading.Thread(target=_do_login, daemon=True)
    t.start()
    t.join(timeout=45)

    if t.is_alive():
        return {"error": "Authentication timed out (45s)."}
    return result
