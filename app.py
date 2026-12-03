"""Multi-user stateless FastAPI web application for Google Drive Organizer."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit
from xml.sax.saxutils import escape as xml_escape

import uvicorn
from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from pydantic import BaseModel, Field

import organize_drive as od

os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
load_dotenv(override=False)

APP_DIR = Path(__file__).resolve().parent
SESSION_COOKIE_NAME = "gdo_session"
OAUTH_FLOW_COOKIE_NAME = "gdo_oauth_flow"
SESSION_MAX_AGE_SECONDS = 7 * 24 * 3600
OAUTH_FLOW_MAX_AGE_SECONDS = 600
TESTING_SCOPE = "https://www.googleapis.com/auth/drive"
PUBLIC_SCOPE = "https://www.googleapis.com/auth/drive.file"
YEAR_SUBFOLDER_RE = re.compile(r"^\d{4}$")

_FALLBACK_SESSION_SECRET = secrets.token_hex(32)
_WARNED_EPHEMERAL_SECRET = False

logger = logging.getLogger("drive_organizer.web")


@dataclass(frozen=True)
class WebAppConfig:
    """Runtime settings for the multi-user FastAPI application."""

    google_client_id: str = ""
    google_client_secret: str = ""
    redirect_uri: str = "http://localhost:8000/auth/callback"
    app_base_url: str = "http://localhost:8000"
    secret_key: str = ""
    scope_mode: str = "testing"
    google_picker_api_key: str = ""
    google_app_id: str = ""
    excluded_folders: tuple[str, ...] = ("Colab Notebooks",)

    @property
    def oauth_configured(self) -> bool:
        """Return True when Google OAuth web client credentials are set."""
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def oauth_scope(self) -> str:
        """Return the active Google Drive OAuth scope for the configured mode."""
        return PUBLIC_SCOPE if self.scope_mode == "public" else TESTING_SCOPE


class CookieCipher:
    """Signed and encrypted stateless HTTP-only session cookie codec."""

    def __init__(self, secret: str) -> None:
        digest = hashlib.sha256(secret.encode("utf-8")).digest()
        self._fernet = Fernet(base64.urlsafe_b64encode(digest))
        self._serializer = URLSafeTimedSerializer(
            secret,
            salt="gdo-session-v1",
            signer_kwargs={"digest_method": hashlib.sha256},
        )

    def seal(self, payload: dict[str, Any]) -> str:
        """Serialize, encrypt, and sign a JSON payload into an opaque token."""
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        encrypted = self._fernet.encrypt(raw).decode("ascii")
        return str(self._serializer.dumps(encrypted))

    def unseal(self, token: str | None, *, max_age: int) -> dict[str, Any] | None:
        """Verify signature and decrypt a token within max_age seconds, or return None."""
        if not token:
            return None
        try:
            encrypted = self._serializer.loads(token, max_age=max_age)
            if not isinstance(encrypted, str):
                return None
            decrypted = self._fernet.decrypt(encrypted.encode("ascii"), ttl=max_age)
            parsed = json.loads(decrypted.decode("utf-8"))
        except (
            SignatureExpired,
            BadSignature,
            InvalidToken,
            ValueError,
            TypeError,
            UnicodeDecodeError,
        ):
            return None
        return parsed if isinstance(parsed, dict) else None


class ScanRequestPayload(BaseModel):
    """Request body for scanning Drive items in testing or public Picker mode."""

    excluded_folders: list[str] = Field(default_factory=lambda: ["Colab Notebooks"])
    selected_ids: list[str] = Field(default_factory=list)


class SnippetItemPayload(BaseModel):
    """Minimal file descriptor for extracting a 500-character content snippet."""

    file_id: str
    original_name: str
    mime_type: str
    size_bytes: int = 0


class SnippetsRequestPayload(BaseModel):
    """Batch request body for content snippet extraction."""

    items: list[SnippetItemPayload] = Field(default_factory=list, max_length=30)


class ScannedFilePayload(BaseModel):
    """Serialized Drive file metadata passed back for final plan generation."""

    file_id: str
    original_name: str
    mime_type: str
    parent_ids: list[str] = Field(default_factory=list)
    original_folder_hint: str = ""
    is_in_root: bool = False
    created_time: str = ""
    modified_time: str = ""
    size_bytes: int = 0
    can_move: bool = True
    can_rename: bool = True
    flattened_root_name: str = ""


class RawDecisionPayload(BaseModel):
    """Client-side LLM classification decision for a single scanned file."""

    index: int
    main_folder: str = "Needs Review"
    subfolder: str = ""
    clean_filename: str = ""


class PlanRequestPayload(BaseModel):
    """Request body for finalizing a dry-run organization plan."""

    files: list[ScannedFilePayload] = Field(default_factory=list)
    decisions: list[RawDecisionPayload] = Field(default_factory=list)


class FolderNodePayload(BaseModel):
    """Serialized folder metadata used during live Phase 1 cleanup."""

    folder_id: str
    name: str
    parent_ids: list[str] = Field(default_factory=list)
    folder_path: str = ""
    depth: int = 1
    can_trash: bool = True


class SelectedPlanPayload(BaseModel):
    """User-approved plan row to apply directly in Google Drive."""

    file_id: str
    original_filename: str
    original_folder_path: str = "(Root)"
    flattened_root_filename: str = ""
    proposed_main_folder: str
    proposed_subfolder: str = ""
    proposed_filename: str
    renamed: bool = False
    mime_type: str = "application/octet-stream"
    created_date: str = ""
    size_bytes: int = 0
    can_move: bool = True
    can_rename: bool = True
    parent_ids: list[str] = Field(default_factory=list)
    is_in_root: bool = False


class ApplyRequestPayload(BaseModel):
    """Request body for applying user-checked live changes to Google Drive."""

    confirmed: bool = False
    root_id: str = "root"
    root_existing_names: list[str] = Field(default_factory=list)
    folders: list[FolderNodePayload] = Field(default_factory=list)
    selected_items: list[SelectedPlanPayload] = Field(default_factory=list)


def _derive_app_id(client_id: str) -> str:
    """Derive the Google Cloud Project number prefix from an OAuth Client ID."""
    prefix = client_id.split("-", 1)[0].strip()
    return prefix if prefix.isdigit() else ""


def _resolve_configured_base_url(redirect_uri: str) -> str:
    """Resolve canonical APP_BASE_URL from env, Vercel host env vars, or redirect URI."""
    explicit = os.getenv("APP_BASE_URL", "").strip().rstrip("/")
    if explicit:
        return explicit

    vercel_host = (
        os.getenv("VERCEL_PROJECT_PRODUCTION_URL", "").strip()
        or os.getenv("VERCEL_URL", "").strip()
    )
    if vercel_host:
        normalized = (
            vercel_host if "://" in vercel_host else f"https://{vercel_host}"
        )
        return normalized.rstrip("/")

    parsed = urlsplit(redirect_uri)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return "http://localhost:8000"


def load_web_config() -> WebAppConfig:
    """Load web application settings from `.env` and process environment."""
    global _WARNED_EPHEMERAL_SECRET

    scope_mode = os.getenv("SCOPE_MODE", "testing").strip().lower() or "testing"
    if scope_mode not in {"testing", "public"}:
        raise ValueError("Unsupported SCOPE_MODE. Expected 'testing' or 'public'.")

    secret_key = (
        os.getenv("SECRET_KEY", "").strip()
        or os.getenv("SESSION_SECRET_KEY", "").strip()
    )
    if not secret_key:
        secret_key = _FALLBACK_SESSION_SECRET
        if not _WARNED_EPHEMERAL_SECRET:
            logger.warning(
                "SECRET_KEY is not set; using an ephemeral secret for this process."
            )
            _WARNED_EPHEMERAL_SECRET = True

    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    raw_redirect_uri = os.getenv("REDIRECT_URI", "").strip()
    app_base_url = _resolve_configured_base_url(raw_redirect_uri)
    redirect_uri = raw_redirect_uri or f"{app_base_url}/auth/callback"
    picker_key = os.getenv("GOOGLE_PICKER_API_KEY", "").strip()
    app_id = os.getenv("GOOGLE_APP_ID", "").strip() or _derive_app_id(client_id)

    raw_excluded = os.getenv("EXCLUDED_FOLDERS", "Colab Notebooks")
    excluded_list: list[str] = []
    seen_excluded: set[str] = set()
    for entry in raw_excluded.split(","):
        cleaned = entry.strip()
        if cleaned and cleaned.casefold() not in seen_excluded:
            seen_excluded.add(cleaned.casefold())
            excluded_list.append(cleaned)
    if "colab notebooks" not in seen_excluded:
        excluded_list.insert(0, "Colab Notebooks")

    return WebAppConfig(
        google_client_id=client_id,
        google_client_secret=client_secret,
        redirect_uri=redirect_uri,
        app_base_url=app_base_url,
        secret_key=secret_key,
        scope_mode=scope_mode,
        google_picker_api_key=picker_key,
        google_app_id=app_id,
        excluded_folders=tuple(excluded_list),
    )


def _is_secure_request(request: Request, cfg: WebAppConfig) -> bool:
    """Return True when session cookies should carry the Secure attribute."""
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return (
        cfg.app_base_url.lower().startswith("https://")
        or cfg.redirect_uri.lower().startswith("https://")
        or request.url.scheme == "https"
        or forwarded_proto == "https"
    )


def _build_oauth_flow(cfg: WebAppConfig, *, state: str | None = None) -> Flow:
    """Construct a Google Web Application OAuth 2.0 Flow from environment config."""
    client_config = {
        "web": {
            "client_id": cfg.google_client_id,
            "client_secret": cfg.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    }
    return Flow.from_client_config(
        client_config,
        scopes=[cfg.oauth_scope],
        state=state,
        redirect_uri=cfg.redirect_uri,
    )


def _format_expiry_iso(expiry: datetime | None) -> str:
    """Format credential expiry as an ISO-8601 UTC string."""
    if expiry is None:
        return ""
    if expiry.tzinfo is None:
        return expiry.replace(tzinfo=UTC).isoformat()
    return expiry.astimezone(UTC).isoformat()


def _parse_naive_utc_expiry(raw_iso: str) -> datetime | None:
    """Parse an ISO-8601 expiry into naive UTC (required by google-auth)."""
    if not raw_iso:
        return None
    dt = od.parse_drive_datetime(raw_iso)
    if dt is None:
        return None
    return dt.astimezone(UTC).replace(tzinfo=None)


def _serialize_session_cookie(
    creds: Credentials,
    cfg: WebAppConfig,
    user_email: str,
) -> str:
    """Encrypt and sign OAuth tokens (never client_secret) into a cookie value."""
    cipher = CookieCipher(cfg.secret_key)
    payload = {
        "t": creds.token or "",
        "r": creds.refresh_token or "",
        "e": _format_expiry_iso(creds.expiry),
        "s": cfg.scope_mode,
        "u": user_email,
    }
    return cipher.seal(payload)


def _set_session_cookie(
    response: Response,
    request: Request,
    cfg: WebAppConfig,
    token_value: str,
) -> None:
    """Attach the signed, encrypted HttpOnly session cookie to the response."""
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token_value,
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_is_secure_request(request, cfg),
        path="/",
    )


def _get_authenticated_credentials(
    request: Request,
    response: Response,
    cfg: WebAppConfig,
) -> tuple[Credentials, str]:
    """Read, verify, and refresh Google OAuth credentials from the session cookie."""
    cipher = CookieCipher(cfg.secret_key)
    raw_cookie = request.cookies.get(SESSION_COOKIE_NAME)
    session = cipher.unseal(raw_cookie, max_age=SESSION_MAX_AGE_SECONDS)
    if not session or not session.get("t"):
        raise HTTPException(status_code=401, detail="Please sign in with Google first.")
    if session.get("s") != cfg.scope_mode:
        raise HTTPException(
            status_code=401,
            detail="OAuth scope mode changed. Please sign in with Google again.",
        )

    creds = Credentials(
        token=str(session.get("t", "")),
        refresh_token=str(session.get("r", "")) or None,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=cfg.google_client_id,
        client_secret=cfg.google_client_secret,
        scopes=[cfg.oauth_scope],
        expiry=_parse_naive_utc_expiry(str(session.get("e", ""))),
    )
    user_email = str(session.get("u", ""))

    if creds.expired:
        if not creds.refresh_token:
            raise HTTPException(
                status_code=401,
                detail="Google session expired. Please sign in again.",
            )
        try:
            creds.refresh(GoogleAuthRequest())
        except RefreshError as exc:
            raise HTTPException(
                status_code=401,
                detail="Google session expired or was revoked. Please sign in again.",
            ) from exc
        refreshed_cookie = _serialize_session_cookie(creds, cfg, user_email)
        _set_session_cookie(response, request, cfg, refreshed_cookie)

    return creds, user_email


def _build_drive_service(creds: Credentials) -> Any:
    """Build a Google Drive v3 API client for the authenticated user."""
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def _parse_excluded_folders(names: list[str]) -> frozenset[str]:
    """Normalize excluded folder names and ensure Colab Notebooks is always excluded."""
    excluded = {name.strip().casefold() for name in names if name.strip()}
    excluded.add("colab notebooks")
    return frozenset(excluded)


app = FastAPI(
    title="Google Drive Organizer",
    description="Minimalist multi-user Google Drive organizer with client-side LLM sorting.",
)
app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(APP_DIR / "templates"))


def _resolve_base_url(request: Request, cfg: WebAppConfig) -> str:
    """Return canonical public base URL without trailing slash."""
    return (cfg.app_base_url or str(request.base_url)).rstrip("/")


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    """Serve the minimalist single-page Google Drive Organizer interface."""
    cfg = load_web_config()
    base_url = _resolve_base_url(request, cfg)
    return templates.TemplateResponse(
        request,
        "index.html",
        {"app_base_url": base_url, "canonical_url": f"{base_url}/"},
    )


@app.get("/index.html", include_in_schema=False)
def index_html_redirect() -> RedirectResponse:
    """Redirect direct /index.html requests to the canonical root URL."""
    return RedirectResponse(url="/", status_code=307)


@app.get("/privacy", response_class=HTMLResponse)
def privacy_policy(request: Request) -> HTMLResponse:
    """Serve the static Privacy Policy page."""
    cfg = load_web_config()
    base_url = _resolve_base_url(request, cfg)
    return templates.TemplateResponse(
        request,
        "privacy.html",
        {"app_base_url": base_url, "canonical_url": f"{base_url}/privacy"},
    )


@app.get("/terms", response_class=HTMLResponse)
def terms_of_service(request: Request) -> HTMLResponse:
    """Serve the static Terms of Service page."""
    cfg = load_web_config()
    base_url = _resolve_base_url(request, cfg)
    return templates.TemplateResponse(
        request,
        "terms.html",
        {"app_base_url": base_url, "canonical_url": f"{base_url}/terms"},
    )


FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 87.3 78">'
    '<path d="m6.6 66.85 3.85 6.65c.8 1.4 1.95 2.5 3.3 3.3l13.75-23.8h-27.5c0 1.55.4 3.1 1.2 4.5z" fill="#0066da"/>'
    '<path d="m43.65 25-13.75-23.8c-1.35.8-2.5 1.9-3.3 3.3l-25.4 44a9.06 9.06 0 0 0 -1.2 4.5h27.5z" fill="#00ac47"/>'
    '<path d="m73.55 76.8c1.35-.8 2.5-1.9 3.3-3.3l1.6-2.75 7.65-13.25c.8-1.4 1.2-2.95 1.2-4.5h-27.502l5.852 11.5z" fill="#ea4335"/>'
    '<path d="m43.65 25 13.75-23.8c-1.35-.8-2.9-1.2-4.5-1.2h-18.5c-1.6 0-3.15.45-4.5 1.2z" fill="#00832d"/>'
    '<path d="m59.8 53h-32.3l-13.75 23.8c1.35.8 2.9 1.2 4.5 1.2h50.8c1.6 0 3.15-.45 4.5-1.2z" fill="#2684fc"/>'
    '<path d="m73.4 26.5-12.7-22c-.8-1.4-1.95-2.5-3.3-3.3l-13.75 23.8 16.15 28h27.45c0-1.55-.4-3.1-1.2-4.5z" fill="#ffba00"/>'
    "</svg>"
)


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    """Serve the Google Drive Organizer SVG icon for browser favicon requests."""
    return Response(
        content=FAVICON_SVG,
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots_txt(request: Request) -> PlainTextResponse:
    """Serve crawler instructions pointing to /sitemap.xml."""
    cfg = load_web_config()
    base_url = _resolve_base_url(request, cfg)
    content = f"User-agent: *\nAllow: /\n\nSitemap: {base_url}/sitemap.xml\n"
    return PlainTextResponse(content=content)


@app.get("/sitemap.xml")
def sitemap_xml(request: Request) -> Response:
    """Serve XML sitemap listing public indexable routes for Google Search Console."""
    cfg = load_web_config()
    base_url = _resolve_base_url(request, cfg)
    entries = [
        (f"{base_url}/", "weekly", "1.0"),
        (f"{base_url}/privacy", "monthly", "0.5"),
        (f"{base_url}/terms", "monthly", "0.5"),
    ]
    url_nodes = "\n".join(
        (
            "  <url>\n"
            f"    <loc>{xml_escape(loc)}</loc>\n"
            f"    <changefreq>{freq}</changefreq>\n"
            f"    <priority>{priority}</priority>\n"
            "  </url>"
        )
        for loc, freq, priority in entries
    )
    xml_body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{url_nodes}\n"
        "</urlset>\n"
    )
    return Response(content=xml_body, media_type="application/xml")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Lightweight health check endpoint for container and PaaS probes."""
    return {"status": "ok"}


@app.get("/api/config")
def api_config(request: Request) -> dict[str, Any]:
    """Return runtime OAuth, Picker, and taxonomy configuration for the frontend."""
    cfg = load_web_config()
    cipher = CookieCipher(cfg.secret_key)
    session = cipher.unseal(
        request.cookies.get(SESSION_COOKIE_NAME),
        max_age=SESSION_MAX_AGE_SECONDS,
    )
    authenticated = bool(
        session and session.get("t") and session.get("s") == cfg.scope_mode
    )
    user_email = str(session.get("u", "")) if authenticated and session else ""

    return {
        "authenticated": authenticated,
        "user_email": user_email,
        "oauth_configured": cfg.oauth_configured,
        "scope_mode": cfg.scope_mode,
        "required_scope": cfg.oauth_scope,
        "picker_enabled": cfg.scope_mode == "public",
        "picker_api_key_configured": bool(cfg.google_picker_api_key),
        "excluded_folders_default": ", ".join(cfg.excluded_folders),
        "allowed_top_folders": list(od.ALLOWED_TOP_FOLDERS),
        "batch_size": od.CLOUD_BATCH_SIZE,
        "cloud_batch_size": od.CLOUD_BATCH_SIZE,
        "ollama_batch_size": od.OLLAMA_BATCH_SIZE,
        "snippet_limit": od.SNIPPET_LIMIT,
    }


@app.get("/auth/login")
def auth_login(request: Request) -> RedirectResponse:
    """Start the Google OAuth 2.0 Web Application sign-in redirect."""
    cfg = load_web_config()
    if os.getenv("VERCEL") == "1" and not (
        os.getenv("SECRET_KEY", "").strip() or os.getenv("SESSION_SECRET_KEY", "").strip()
    ):
        raise HTTPException(
            status_code=500,
            detail="SECRET_KEY must be set in Vercel Environment Variables.",
        )
    if not cfg.oauth_configured:
        raise HTTPException(
            status_code=400,
            detail="GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be configured on the server.",
        )

    flow = _build_oauth_flow(cfg)
    auth_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="false",
        prompt="consent",
    )
    cipher = CookieCipher(cfg.secret_key)
    flow_cookie = cipher.seal(
        {
            "state": state,
            "cv": getattr(flow, "code_verifier", None) or "",
            "mode": cfg.scope_mode,
        }
    )

    redirect = RedirectResponse(url=auth_url, status_code=302)
    redirect.set_cookie(
        key=OAUTH_FLOW_COOKIE_NAME,
        value=flow_cookie,
        max_age=OAUTH_FLOW_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_is_secure_request(request, cfg),
        path="/",
    )
    return redirect


@app.get("/auth/callback")
def auth_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Handle Google's OAuth 2.0 callback and store credentials in an HttpOnly cookie."""
    cfg = load_web_config()
    if error:
        return RedirectResponse(url=f"/?auth_error={quote(error)}", status_code=302)
    if not cfg.oauth_configured:
        raise HTTPException(status_code=400, detail="Google OAuth is not configured.")

    cipher = CookieCipher(cfg.secret_key)
    flow_data = cipher.unseal(
        request.cookies.get(OAUTH_FLOW_COOKIE_NAME),
        max_age=OAUTH_FLOW_MAX_AGE_SECONDS,
    )
    expected_state = str(flow_data.get("state", "")) if flow_data else ""
    if (
        not flow_data
        or not state
        or not code
        or not expected_state
        or not secrets.compare_digest(state, expected_state)
    ):
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state parameter.")

    flow = _build_oauth_flow(cfg, state=expected_state)
    code_verifier = str(flow_data.get("cv", ""))
    if code_verifier:
        flow.code_verifier = code_verifier
    flow.fetch_token(code=code)
    creds = flow.credentials

    user_email = ""
    try:
        service = _build_drive_service(creds)
        about = service.about().get(fields="user(emailAddress)").execute()
        user_email = str(about.get("user", {}).get("emailAddress", ""))
    except Exception:
        user_email = ""

    session_value = _serialize_session_cookie(creds, cfg, user_email)
    redirect = RedirectResponse(url="/", status_code=302)
    _set_session_cookie(redirect, request, cfg, session_value)
    redirect.delete_cookie(key=OAUTH_FLOW_COOKIE_NAME, path="/")
    return redirect


@app.post("/auth/logout")
def auth_logout() -> Response:
    """Clear the user's encrypted OAuth session cookies."""
    resp = Response(
        content=json.dumps({"logged_out": True}),
        media_type="application/json",
    )
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    resp.delete_cookie(key=OAUTH_FLOW_COOKIE_NAME, path="/")
    return resp


@app.get("/api/auth/picker-token")
def api_picker_token(request: Request, response: Response) -> dict[str, str]:
    """Return the user's OAuth access token for embedding Google Picker in public mode."""
    cfg = load_web_config()
    if cfg.scope_mode != "public":
        raise HTTPException(
            status_code=400,
            detail="Google Picker token is only available when SCOPE_MODE=public.",
        )
    creds, _ = _get_authenticated_credentials(request, response, cfg)
    return {
        "access_token": creds.token or "",
        "picker_api_key": cfg.google_picker_api_key,
        "app_id": cfg.google_app_id,
    }


@app.post("/api/drive/scan")
def api_drive_scan(
    payload: ScanRequestPayload,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    """Scan My Drive (testing) or user-selected Picker items (public) for Dry Run."""
    cfg = load_web_config()
    creds, _ = _get_authenticated_credentials(request, response, cfg)
    service = _build_drive_service(creds)
    excluded_set = _parse_excluded_folders(payload.excluded_folders)

    if cfg.scope_mode == "public":
        if not payload.selected_ids:
            raise HTTPException(
                status_code=400,
                detail="Select at least one file or folder using Google Picker first.",
            )
        scan = od.scan_selected_drive_items(service, payload.selected_ids, excluded_set)
    else:
        scan = od.scan_my_drive(service, excluded_set)

    flattened_count, trashed_count = od.flatten_to_root(
        service,
        scan,
        dry_run=True,
        scope_mode=cfg.scope_mode,
    )

    serialized_files: list[dict[str, Any]] = []
    for item in scan.files:
        needs_snippet = bool(
            item.mime_type in od.EXPORTABLE_GOOGLE_MIMES or od._is_readable_text_file(item)
        )
        serialized_files.append(
            {
                "file_id": item.file_id,
                "original_name": item.original_name,
                "mime_type": item.mime_type,
                "parent_ids": item.parent_ids,
                "original_folder_hint": item.original_folder_hint,
                "is_in_root": item.is_in_root,
                "created_time": item.created_time,
                "modified_time": item.modified_time,
                "created_date": od._format_created_date(item),
                "size_bytes": item.size_bytes,
                "can_move": item.can_move,
                "can_rename": item.can_rename,
                "flattened_root_name": item.flattened_root_name,
                "needs_snippet": needs_snippet,
            }
        )

    serialized_folders = [
        {
            "folder_id": folder.folder_id,
            "name": folder.name,
            "parent_ids": folder.parent_ids,
            "folder_path": folder.folder_path,
            "depth": folder.depth,
            "can_trash": folder.can_trash,
        }
        for folder in scan.folders
    ]

    return {
        "root_id": scan.root_id,
        "root_existing_names": sorted(scan.root_existing_names),
        "folders": serialized_folders,
        "files": serialized_files,
        "flattened_preview_count": flattened_count,
        "trashed_folder_preview_count": trashed_count,
    }


@app.post("/api/drive/snippets")
def api_drive_snippets(
    payload: SnippetsRequestPayload,
    request: Request,
    response: Response,
) -> dict[str, dict[str, str]]:
    """Extract up to 500 chars/bytes per readable file transiently for browser LLM use."""
    cfg = load_web_config()
    creds, _ = _get_authenticated_credentials(request, response, cfg)
    service = _build_drive_service(creds)

    snippets: dict[str, str] = {}
    for entry in payload.items:
        try:
            item = od.DriveFileItem(
                file_id=entry.file_id,
                original_name=entry.original_name,
                mime_type=entry.mime_type,
                parent_ids=[],
                original_folder_hint="",
                is_in_root=True,
                created_time="",
                modified_time="",
                size_bytes=entry.size_bytes,
            )
            snippets[entry.file_id] = od.extract_content_snippet(service, item)
        except Exception as exc:
            logger.warning("Snippet extraction failed for '%s': %s", entry.file_id, exc)
            snippets[entry.file_id] = ""

    return {"snippets": snippets}


def _plan_item_to_dict(plan: od.PlannedFileAction, item: od.DriveFileItem) -> dict[str, Any]:
    """Serialize a PlannedFileAction row for the web preview table."""
    return {
        "file_id": plan.file_id,
        "original_filename": plan.original_filename,
        "original_folder_path": plan.original_folder_path,
        "flattened_root_filename": plan.flattened_root_filename,
        "proposed_main_folder": plan.proposed_main_folder,
        "proposed_subfolder": plan.proposed_subfolder,
        "proposed_full_folder_path": plan.proposed_full_folder_path,
        "proposed_filename": plan.proposed_filename,
        "renamed": plan.renamed,
        "mime_type": plan.mime_type,
        "created_date": plan.created_date,
        "size_bytes": plan.size_bytes,
        "status": plan.status,
        "can_move": plan.can_move,
        "can_rename": plan.can_rename,
        "error_reason": plan.error_reason,
        "parent_ids": item.parent_ids,
        "is_in_root": item.is_in_root,
    }


@app.post("/api/drive/plan")
def api_drive_plan(
    payload: PlanRequestPayload,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    """Apply canonical Archive, >=2 subfolder, and filename rules to client LLM output."""
    cfg = load_web_config()
    _get_authenticated_credentials(request, response, cfg)

    decision_by_idx = {d.index: d for d in payload.decisions}
    valid_items: list[od.DriveFileItem] = []
    valid_decisions: list[od.RawClassification] = []
    valid_positions: list[int] = []
    result_items: list[dict[str, Any] | None] = [None] * len(payload.files)

    for idx, f in enumerate(payload.files):
        try:
            item = od.DriveFileItem(
                file_id=f.file_id,
                original_name=f.original_name,
                mime_type=f.mime_type,
                parent_ids=f.parent_ids,
                original_folder_hint=f.original_folder_hint,
                is_in_root=f.is_in_root,
                created_time=f.created_time,
                modified_time=f.modified_time,
                size_bytes=f.size_bytes,
                can_move=f.can_move,
                can_rename=f.can_rename,
                flattened_root_name=f.flattened_root_name or f.original_name,
            )
            decision = decision_by_idx.get(idx)
            if decision is None:
                raw_decision = od.RawClassification(
                    index=idx,
                    main_folder="Needs Review",
                    subfolder="",
                    clean_filename=item.original_name,
                )
            else:
                raw_decision = od.RawClassification(
                    index=idx,
                    main_folder=decision.main_folder,
                    subfolder=decision.subfolder,
                    clean_filename=decision.clean_filename,
                )
            valid_items.append(item)
            valid_decisions.append(raw_decision)
            valid_positions.append(idx)
        except Exception as exc:
            err_msg = od._format_drive_error(exc)
            result_items[idx] = {
                "file_id": f.file_id,
                "original_filename": f.original_name,
                "original_folder_path": f.original_folder_hint or "(Root)",
                "flattened_root_filename": f.flattened_root_name or f.original_name,
                "proposed_main_folder": "Needs Review",
                "proposed_subfolder": "",
                "proposed_full_folder_path": "Needs Review",
                "proposed_filename": f.original_name or "Untitled File",
                "renamed": False,
                "mime_type": f.mime_type,
                "created_date": "",
                "size_bytes": f.size_bytes,
                "status": "NEEDS_REVIEW",
                "can_move": f.can_move,
                "can_rename": f.can_rename,
                "error_reason": err_msg,
                "parent_ids": list(f.parent_ids),
                "is_in_root": f.is_in_root,
            }

    if valid_items:
        plans = od.finalize_organization_plan(valid_items, valid_decisions, dry_run=True)
        for pos, item, plan in zip(valid_positions, valid_items, plans, strict=True):
            try:
                result_items[pos] = _plan_item_to_dict(plan, item)
            except Exception as exc:
                err_msg = od._format_drive_error(exc)
                result_items[pos] = {
                    "file_id": item.file_id,
                    "original_filename": item.original_name,
                    "original_folder_path": item.original_folder_hint or "(Root)",
                    "flattened_root_filename": item.flattened_root_name or item.original_name,
                    "proposed_main_folder": "Needs Review",
                    "proposed_subfolder": "",
                    "proposed_full_folder_path": "Needs Review",
                    "proposed_filename": item.original_name or "Untitled File",
                    "renamed": False,
                    "mime_type": item.mime_type,
                    "created_date": "",
                    "size_bytes": item.size_bytes,
                    "status": "NEEDS_REVIEW",
                    "can_move": item.can_move,
                    "can_rename": item.can_rename,
                    "error_reason": err_msg,
                    "parent_ids": list(item.parent_ids),
                    "is_in_root": item.is_in_root,
                }

    finalized_rows = [row for row in result_items if row is not None]
    renamed_count = sum(1 for row in finalized_rows if row.get("renamed"))

    return {
        "total": len(finalized_rows),
        "renamed_count": renamed_count,
        "items": finalized_rows,
    }


def _validate_selected_plan(item: SelectedPlanPayload) -> tuple[str, str, str]:
    """Validate and normalize user-selected destination folder and filename."""
    raw_main = item.proposed_main_folder.strip()
    sanitized_main = od.sanitize_drive_name(raw_main, is_folder=True) if raw_main else ""
    main_folder = od.CANONICAL_FOLDER_LOOKUP.get(sanitized_main.casefold())
    if not main_folder:
        raise ValueError(f"Invalid destination folder '{item.proposed_main_folder}'.")

    raw_sub = item.proposed_subfolder.strip()
    if main_folder == "Archive":
        if YEAR_SUBFOLDER_RE.match(raw_sub):
            subfolder = od.sanitize_drive_name(raw_sub, is_folder=True)
        elif raw_sub:
            clean_sub = od.format_clean_title_case(raw_sub)
            subfolder = od.sanitize_drive_name(clean_sub, is_folder=True) if clean_sub else ""
        else:
            subfolder = ""
    else:
        if raw_sub:
            clean_sub = od.format_clean_title_case(raw_sub)
            subfolder = od.sanitize_drive_name(clean_sub, is_folder=True) if clean_sub else ""
        else:
            subfolder = ""

    # Untouched files (keep original name or read-only rename) must never fail on Drive-existing chars.
    if not item.can_rename or item.proposed_filename == item.original_filename:
        filename = item.original_filename or "Untitled File"
    else:
        folder_hint = "" if item.original_folder_path == "(Root)" else item.original_folder_path
        if (
            od.should_preserve_exact_filename(
                item.original_filename,
                item.mime_type,
                folder_hint,
                main_folder,
            )
            and "/" not in item.proposed_filename
            and "\\" not in item.proposed_filename
            and item.proposed_filename.strip()
        ):
            filename = item.proposed_filename.strip()[: od.MAX_DRIVE_NAME_LENGTH]
        else:
            has_leading_date = bool(
                od.LEADING_DATE_STAMP_RE.match(item.proposed_filename.strip())
            )
            filename = od.sanitize_drive_name(
                item.proposed_filename,
                is_renamed=has_leading_date,
                mime_type=item.mime_type,
            )

    return main_folder, subfolder, filename


@app.post("/api/drive/apply")
def api_drive_apply(
    payload: ApplyRequestPayload,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    """Apply checked Dry Run items directly to the user's Google Drive."""
    cfg = load_web_config()
    creds, _ = _get_authenticated_credentials(request, response, cfg)

    if not payload.confirmed:
        raise HTTPException(
            status_code=400,
            detail="Live changes require explicit confirmation before running.",
        )
    if not payload.selected_items:
        raise HTTPException(
            status_code=400,
            detail="Select at least one file in the Dry Run Preview table before applying.",
        )

    service = _build_drive_service(creds)

    valid_drive_items: list[od.DriveFileItem] = []
    valid_plans: list[od.PlannedFileAction] = []
    all_plans: list[od.PlannedFileAction] = []

    for entry in payload.selected_items:
        try:
            main_folder, subfolder, filename = _validate_selected_plan(entry)
            full_path = f"{main_folder} / {subfolder}" if subfolder else main_folder
            drive_item = od.DriveFileItem(
                file_id=entry.file_id,
                original_name=entry.original_filename,
                mime_type=entry.mime_type,
                parent_ids=list(entry.parent_ids),
                original_folder_hint=(
                    "" if entry.original_folder_path == "(Root)" else entry.original_folder_path
                ),
                is_in_root=entry.is_in_root,
                created_time="",
                modified_time="",
                size_bytes=entry.size_bytes,
                can_move=entry.can_move,
                can_rename=entry.can_rename,
                flattened_root_name=entry.flattened_root_filename or entry.original_filename,
            )
            plan = od.PlannedFileAction(
                file_id=entry.file_id,
                original_filename=entry.original_filename,
                original_folder_path=entry.original_folder_path,
                flattened_root_filename=entry.flattened_root_filename or entry.original_filename,
                proposed_main_folder=main_folder,
                proposed_subfolder=subfolder,
                proposed_full_folder_path=full_path,
                proposed_filename=filename,
                renamed=(filename != entry.original_filename),
                mime_type=entry.mime_type,
                created_date=entry.created_date,
                size_bytes=entry.size_bytes,
                status="PENDING_MOVE",
                can_move=entry.can_move,
                can_rename=entry.can_rename,
            )
            valid_drive_items.append(drive_item)
            valid_plans.append(plan)
            all_plans.append(plan)
        except Exception as exc:
            err_msg = od._format_drive_error(exc)
            all_plans.append(
                od.PlannedFileAction(
                    file_id=entry.file_id,
                    original_filename=entry.original_filename,
                    original_folder_path=entry.original_folder_path,
                    flattened_root_filename=entry.flattened_root_filename or entry.original_filename,
                    proposed_main_folder=entry.proposed_main_folder or "Needs Review",
                    proposed_subfolder=entry.proposed_subfolder,
                    proposed_full_folder_path=entry.proposed_main_folder or "Needs Review",
                    proposed_filename=entry.proposed_filename or entry.original_filename,
                    renamed=False,
                    mime_type=entry.mime_type,
                    created_date=entry.created_date,
                    size_bytes=entry.size_bytes,
                    status="FAILED",
                    can_move=entry.can_move,
                    can_rename=entry.can_rename,
                    error_reason=err_msg,
                )
            )

    applied_count = 0
    flattened_count = 0
    trashed_count = 0

    if valid_plans:
        scan = od.ScanResult(
            root_id=payload.root_id or "root",
            root_existing_names={name.casefold() for name in payload.root_existing_names},
            folders=[
                od.DriveFolderNode(
                    folder_id=folder.folder_id,
                    name=folder.name,
                    parent_ids=list(folder.parent_ids),
                    folder_path=folder.folder_path,
                    depth=folder.depth,
                    can_trash=folder.can_trash,
                )
                for folder in payload.folders
            ],
            files=valid_drive_items,
        )

        flattened_count, trashed_count = od.flatten_to_root(
            service,
            scan,
            dry_run=False,
            scope_mode=cfg.scope_mode,
        )
        for drive_item, plan in zip(valid_drive_items, valid_plans, strict=True):
            plan.flattened_root_filename = drive_item.flattened_root_name or plan.original_filename
            if drive_item.flatten_error:
                plan.status = "FAILED"
                plan.error_reason = drive_item.flatten_error

        phase2_plans = [p for p in valid_plans if p.status != "FAILED"]
        if phase2_plans:
            applied_count = od.apply_phase2_organization(service, scan.root_id, phase2_plans)

    failed_count = sum(1 for plan in all_plans if plan.status == "FAILED")

    return {
        "applied_count": applied_count,
        "failed_count": failed_count,
        "flattened_count": flattened_count,
        "trashed_folder_count": trashed_count,
        "items": [
            {
                "file_id": plan.file_id,
                "proposed_filename": plan.proposed_filename,
                "proposed_full_folder_path": plan.proposed_full_folder_path,
                "status": plan.status,
                "error_reason": plan.error_reason,
            }
            for plan in all_plans
        ],
    }


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for running the FastAPI server locally."""
    parser = argparse.ArgumentParser(
        description="Run the multi-user Google Drive Organizer FastAPI web application."
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host interface to bind (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port to bind the web server (default: 8000).",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable auto-reload for local development.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Start the FastAPI web server via Uvicorn."""
    args = build_arg_parser().parse_args(argv)
    uvicorn.run(
        "app:app" if args.reload else app,
        host=args.host,
        port=args.port,
        reload=args.reload,
        proxy_headers=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
