"""Unit tests for the multi-user FastAPI Google Drive Organizer web app."""

from __future__ import annotations

import json
import os
import unittest
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import app as web_app
import organize_drive as od


def _make_config(
    *,
    scope_mode: str = "testing",
    client_id: str = "1234567890-abc.apps.googleusercontent.com",
    client_secret: str = "super-secret-oauth-client-secret",
    app_base_url: str = "https://drive-organizer.vercel.app",
) -> web_app.WebAppConfig:
    """Create a deterministic WebAppConfig for unit tests."""
    return web_app.WebAppConfig(
        google_client_id=client_id,
        google_client_secret=client_secret,
        redirect_uri=f"{app_base_url}/auth/callback",
        app_base_url=app_base_url,
        secret_key="unit-test-session-secret-key-at-least-32-bytes",
        scope_mode=scope_mode,
        google_picker_api_key="test-picker-key" if scope_mode == "public" else "",
        google_app_id="1234567890",
        excluded_folders=("Colab Notebooks",),
    )


def _sign_in_test_client(
    client: TestClient,
    cfg: web_app.WebAppConfig,
    *,
    access_token: str = "raw-google-access-token",
    refresh_token: str = "raw-google-refresh-token",
    user_email: str = "user@example.com",
) -> str:
    """Populate a valid encrypted HttpOnly gdo_session cookie on the TestClient."""
    creds = web_app.Credentials(
        token=access_token,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=cfg.google_client_id,
        client_secret=cfg.google_client_secret,
        scopes=[cfg.oauth_scope],
        expiry=(datetime.now(UTC) + timedelta(hours=1)).replace(tzinfo=None),
    )
    sealed = web_app._serialize_session_cookie(creds, cfg, user_email)
    client.cookies.set(web_app.SESSION_COOKIE_NAME, sealed)
    return sealed


class TestWebPagesAndConfig(unittest.TestCase):
    """Tests for minimalist UI rendering, SEO, legal pages, health check, and /api/config."""

    def test_index_and_legal_pages_render_with_seo_tags(self) -> None:
        cfg = _make_config()
        with patch.object(web_app, "load_web_config", return_value=cfg):
            with TestClient(web_app.app) as client:
                res = client.get("/")
                self.assertEqual(res.status_code, 200)
                html = res.text
                self.assertIn("Google Drive Organizer", html)
                self.assertIn("<svg", html)
                self.assertIn('<meta name="description"', html)
                self.assertIn(
                    '<link rel="canonical" href="https://drive-organizer.vercel.app/">',
                    html,
                )
                self.assertIn('property="og:title"', html)
                self.assertIn('property="og:description"', html)
                self.assertIn('property="og:type" content="website"', html)
                self.assertIn("gemini-3.5-flash-lite", html)
                self.assertIn("gemini-3.8-flash", html)
                self.assertIn('list="geminiModelsList"', html)
                self.assertIn('role="tabpanel"', html)
                self.assertIn('<link rel="icon"', html)
                self.assertIn("http://localhost:11434", html)
                self.assertIn("Test Connection", html)
                self.assertIn("Run Dry Run Preview", html)
                self.assertIn("Apply Live Changes", html)
                self.assertIn('id="restoreDryRunBtn"', html)
                self.assertIn("Restore last dry run", html)
                self.assertIn('id="progressMetaRow" class="progress-meta hidden"', html)
                self.assertIn('id="progressStepText"', html)
                self.assertIn('id="progressEtaText"', html)
                self.assertIn('<details id="logDetails" class="log-details">', html)
                self.assertIn("<summary>Activity log</summary>", html)
                self.assertIn('id="logFeed"', html)
                self.assertIn('href="/privacy"', html)
                self.assertIn('href="/terms"', html)

                favicon = client.get("/favicon.ico")
                self.assertEqual(favicon.status_code, 200)
                self.assertIn("image/svg+xml", favicon.headers["content-type"])

                index_redir = client.get("/index.html", follow_redirects=False)
                self.assertEqual(index_redir.status_code, 307)
                self.assertEqual(index_redir.headers["location"], "/")
                index_followed = client.get("/index.html")
                self.assertEqual(index_followed.status_code, 200)
                self.assertIn("Google Drive Organizer", index_followed.text)
                self.assertNotIn('{"detail":"Not Found"}', index_followed.text)

                css_res = client.get("/static/styles.css")
                self.assertEqual(css_res.status_code, 200)
                js_res = client.get("/static/app.js")
                self.assertEqual(js_res.status_code, 200)

                privacy = client.get("/privacy")
                self.assertEqual(privacy.status_code, 200)
                self.assertIn("transiently", privacy.text)
                self.assertIn("localStorage", privacy.text)
                self.assertIn("HttpOnly", privacy.text)
                self.assertIn(
                    '<link rel="canonical" href="https://drive-organizer.vercel.app/privacy">',
                    privacy.text,
                )

                terms = client.get("/terms")
                self.assertEqual(terms.status_code, 200)
                self.assertIn("transiently", terms.text)
                self.assertIn(
                    '<link rel="canonical" href="https://drive-organizer.vercel.app/terms">',
                    terms.text,
                )

                for forbidden in ("—", "|", "·"):
                    self.assertNotIn(forbidden, html)
                    self.assertNotIn(forbidden, privacy.text)
                    self.assertNotIn(forbidden, terms.text)

                health = client.get("/healthz")
                self.assertEqual(health.status_code, 200)
                self.assertEqual(health.json(), {"status": "ok"})

    def test_robots_txt_and_sitemap_xml_use_app_base_url(self) -> None:
        cfg = _make_config(app_base_url="https://drive-organizer.vercel.app")
        with patch.object(web_app, "load_web_config", return_value=cfg):
            with TestClient(web_app.app) as client:
                robots = client.get("/robots.txt")
                self.assertEqual(robots.status_code, 200)
                self.assertIn("text/plain", robots.headers["content-type"])
                self.assertIn("User-agent: *", robots.text)
                self.assertIn("Allow: /", robots.text)
                self.assertIn(
                    "Sitemap: https://drive-organizer.vercel.app/sitemap.xml",
                    robots.text,
                )

                sitemap = client.get("/sitemap.xml")
                self.assertEqual(sitemap.status_code, 200)
                self.assertIn("application/xml", sitemap.headers["content-type"])
                root = ET.fromstring(sitemap.text)
                ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
                locs = [el.text for el in root.findall("sm:url/sm:loc", ns)]
                self.assertEqual(
                    locs,
                    [
                        "https://drive-organizer.vercel.app/",
                        "https://drive-organizer.vercel.app/privacy",
                        "https://drive-organizer.vercel.app/terms",
                    ],
                )

    def test_secret_key_env_and_tampered_cookie_rejected(self) -> None:
        with patch.dict(
            os.environ,
            {
                "SECRET_KEY": "vercel-secret-key-value",
                "APP_BASE_URL": "https://my-app.vercel.app/",
            },
            clear=False,
        ):
            cfg = web_app.load_web_config()
            self.assertEqual(cfg.secret_key, "vercel-secret-key-value")
            self.assertEqual(cfg.app_base_url, "https://my-app.vercel.app")

        cipher_a = web_app.CookieCipher("secret-a")
        cipher_b = web_app.CookieCipher("secret-b")
        token = cipher_a.seal({"t": "abc", "s": "testing"})
        self.assertEqual(cipher_a.unseal(token, max_age=60), {"t": "abc", "s": "testing"})
        self.assertIsNone(cipher_b.unseal(token, max_age=60))
        self.assertIsNone(cipher_a.unseal(token + "tamper", max_age=60))

    def test_vercel_json_routes_to_fastapi_app(self) -> None:
        vercel_path = Path(__file__).resolve().parent.parent / "vercel.json"
        data = json.loads(vercel_path.read_text(encoding="utf-8"))
        self.assertEqual(data["framework"], "fastapi")
        self.assertEqual(data["functions"]["app.py"]["maxDuration"], 60)
        self.assertNotIn("rewrites", data)
        self.assertNotIn("builds", data)
        header_map = {h["key"]: h["value"] for h in data["headers"][0]["headers"]}
        self.assertEqual(header_map["X-Content-Type-Options"], "nosniff")
        self.assertEqual(header_map["Referrer-Policy"], "strict-origin-when-cross-origin")
        self.assertEqual(header_map["X-Frame-Options"], "SAMEORIGIN")

    def test_redirect_uri_defaults_to_app_base_url_callback(self) -> None:
        with patch.dict(
            os.environ,
            {
                "APP_BASE_URL": "https://my-app.vercel.app",
                "REDIRECT_URI": "",
            },
            clear=False,
        ):
            cfg = web_app.load_web_config()
            self.assertEqual(cfg.redirect_uri, "https://my-app.vercel.app/auth/callback")

    def test_api_config_reports_scope_mode_and_auth_state(self) -> None:
        cfg_public = _make_config(scope_mode="public")
        with patch.object(web_app, "load_web_config", return_value=cfg_public):
            with TestClient(web_app.app) as client:
                anon = client.get("/api/config").json()
                self.assertFalse(anon["authenticated"])
                self.assertTrue(anon["oauth_configured"])
                self.assertEqual(anon["scope_mode"], "public")
                self.assertEqual(anon["required_scope"], web_app.PUBLIC_SCOPE)
                self.assertTrue(anon["picker_enabled"])
                self.assertEqual(anon["batch_size"], 25)
                self.assertEqual(anon["cloud_batch_size"], 25)
                self.assertEqual(anon["ollama_batch_size"], 10)
                self.assertEqual(anon["snippet_limit"], 220)

                _sign_in_test_client(client, cfg_public)
                authed = client.get("/api/config").json()
                self.assertTrue(authed["authenticated"])
                self.assertEqual(authed["user_email"], "user@example.com")


class TestOAuthSessionFlow(unittest.TestCase):
    """Tests for Google Web Application OAuth 2.0 flow and encrypted HttpOnly cookies."""

    def test_oauth_login_callback_cookie_encryption_and_logout(self) -> None:
        cfg = _make_config(scope_mode="testing")
        mock_flow = MagicMock()
        mock_flow.code_verifier = "pkce-verifier-123"
        mock_flow.authorization_url.return_value = (
            "https://accounts.google.com/o/oauth2/auth?state=csrf-state-xyz",
            "csrf-state-xyz",
        )
        mock_flow.credentials = web_app.Credentials(
            token="secret-access-token-value",
            refresh_token="secret-refresh-token-value",
            token_uri="https://oauth2.googleapis.com/token",
            client_id=cfg.google_client_id,
            client_secret=cfg.google_client_secret,
            scopes=[cfg.oauth_scope],
            expiry=(datetime.now(UTC) + timedelta(hours=1)).replace(tzinfo=None),
        )

        mock_service = MagicMock()
        mock_service.about().get().execute.return_value = {
            "user": {"emailAddress": "tester@example.com"}
        }

        with (
            patch.object(web_app, "load_web_config", return_value=cfg),
            patch.object(web_app, "_build_oauth_flow", return_value=mock_flow),
            patch.object(web_app, "_build_drive_service", return_value=mock_service),
        ):
            with TestClient(
                web_app.app, base_url="https://drive-organizer.vercel.app"
            ) as client:
                login_res = client.get("/auth/login", follow_redirects=False)
                self.assertEqual(login_res.status_code, 302)
                self.assertIn("accounts.google.com", login_res.headers["location"])
                mock_flow.authorization_url.assert_called_once_with(
                    access_type="offline",
                    include_granted_scopes="false",
                    prompt="consent",
                )
                self.assertIn(web_app.OAUTH_FLOW_COOKIE_NAME, client.cookies)

                bad_state = client.get(
                    "/auth/callback?code=abc&state=wrong-state",
                    follow_redirects=False,
                )
                self.assertEqual(bad_state.status_code, 400)

                cb_res = client.get(
                    "/auth/callback?code=auth-code-123&state=csrf-state-xyz",
                    follow_redirects=False,
                )
                self.assertEqual(cb_res.status_code, 302)
                self.assertEqual(cb_res.headers["location"], "/")
                set_cookie_header = cb_res.headers.get("set-cookie", "")
                self.assertIn("HttpOnly", set_cookie_header)
                self.assertIn("Secure", set_cookie_header)

                raw_session_cookie = client.cookies.get(web_app.SESSION_COOKIE_NAME, "")
                self.assertTrue(raw_session_cookie)
                self.assertNotIn("secret-access-token-value", raw_session_cookie)
                self.assertNotIn("secret-refresh-token-value", raw_session_cookie)
                self.assertNotIn(cfg.google_client_secret, raw_session_cookie)

                cfg_res = client.get("/api/config").json()
                self.assertTrue(cfg_res["authenticated"])
                self.assertEqual(cfg_res["user_email"], "tester@example.com")

                logout_res = client.post("/auth/logout")
                self.assertEqual(logout_res.status_code, 200)
                self.assertFalse(client.get("/api/config").json()["authenticated"])


class TestStatelessDriveEndpoints(unittest.TestCase):
    """Tests for scanning, snippets, plan rules, Picker mode, and selective live apply."""

    def test_unauthenticated_drive_endpoints_return_401(self) -> None:
        cfg = _make_config(scope_mode="testing")
        with patch.object(web_app, "load_web_config", return_value=cfg):
            with TestClient(web_app.app) as client:
                self.assertEqual(client.post("/api/drive/scan", json={}).status_code, 401)
                self.assertEqual(client.post("/api/drive/snippets", json={}).status_code, 401)
                self.assertEqual(client.post("/api/drive/plan", json={}).status_code, 401)
                self.assertEqual(
                    client.post("/api/drive/apply", json={"confirmed": True}).status_code,
                    401,
                )

    def test_public_picker_token_and_selected_scan(self) -> None:
        cfg = _make_config(scope_mode="public")
        mock_service = MagicMock()
        mock_scan = od.ScanResult(
            root_id="root_id",
            folders=[
                od.DriveFolderNode(
                    folder_id="fld_1",
                    name="Photos",
                    parent_ids=["root_id"],
                    folder_path="Photos",
                    depth=1,
                )
            ],
            files=[
                od.DriveFileItem(
                    file_id="f1",
                    original_name="notes.txt",
                    mime_type="text/plain",
                    parent_ids=["fld_1"],
                    original_folder_hint="Photos",
                    is_in_root=False,
                    created_time="2026-06-01T10:00:00Z",
                    modified_time="2026-06-01T10:00:00Z",
                    size_bytes=120,
                )
            ],
        )

        with (
            patch.object(web_app, "load_web_config", return_value=cfg),
            patch.object(web_app, "_build_drive_service", return_value=mock_service),
            patch.object(od, "scan_selected_drive_items", return_value=mock_scan) as mock_sel,
        ):
            with TestClient(web_app.app) as client:
                _sign_in_test_client(client, cfg, access_token="picker-oauth-token")

                token_res = client.get("/api/auth/picker-token")
                self.assertEqual(token_res.status_code, 200)
                self.assertEqual(token_res.json()["access_token"], "picker-oauth-token")
                self.assertEqual(token_res.json()["app_id"], "1234567890")

                empty_scan = client.post("/api/drive/scan", json={"selected_ids": []})
                self.assertEqual(empty_scan.status_code, 400)

                ok_scan = client.post("/api/drive/scan", json={"selected_ids": ["fld_1"]})
                self.assertEqual(ok_scan.status_code, 200)
                data = ok_scan.json()
                self.assertEqual(len(data["files"]), 1)
                self.assertTrue(data["files"][0]["needs_snippet"])
                mock_sel.assert_called_once()

    def test_snippets_plan_and_selective_checkbox_apply(self) -> None:
        cfg = _make_config(scope_mode="testing")
        mock_service = MagicMock()

        with (
            patch.object(web_app, "load_web_config", return_value=cfg),
            patch.object(web_app, "_build_drive_service", return_value=mock_service),
            patch.object(od, "extract_content_snippet", return_value="Sprint plan"),
            patch.object(od, "flatten_to_root", return_value=(1, 0)) as mock_flatten,
            patch.object(od, "apply_phase2_organization", return_value=1) as mock_apply,
        ):
            with TestClient(web_app.app) as client:
                _sign_in_test_client(client, cfg)

                snip_res = client.post(
                    "/api/drive/snippets",
                    json={
                        "items": [
                            {
                                "file_id": "f1",
                                "original_name": "plan.txt",
                                "mime_type": "text/plain",
                                "size_bytes": 42,
                            }
                        ]
                    },
                )
                self.assertEqual(snip_res.status_code, 200)
                self.assertEqual(snip_res.json()["snippets"], {"f1": "Sprint plan"})

                now_year = datetime.now(UTC).strftime("%Y")
                plan_res = client.post(
                    "/api/drive/plan",
                    json={
                        "files": [
                            {
                                "file_id": "f1",
                                "original_name": "IMG_20260512_143022.jpg",
                                "mime_type": "image/jpeg",
                                "parent_ids": ["fld_a"],
                                "original_folder_hint": "Old",
                                "is_in_root": False,
                                "created_time": f"{now_year}-05-12T10:00:00Z",
                                "modified_time": f"{now_year}-05-12T10:00:00Z",
                                "size_bytes": 2048,
                            },
                            {
                                "file_id": "f2",
                                "original_name": "nvidia_driver_560.81_setup.exe",
                                "mime_type": "application/octet-stream",
                                "parent_ids": ["fld_a"],
                                "original_folder_hint": "Drivers",
                                "is_in_root": False,
                                "created_time": f"{now_year}-06-01T10:00:00Z",
                                "modified_time": f"{now_year}-06-01T10:00:00Z",
                                "size_bytes": 4096,
                            },
                        ],
                        "decisions": [
                            {
                                "index": 0,
                                "main_folder": "Photos and Media",
                                "subfolder": "01_grad",
                                "clean_filename": "Ceremony Stage",
                            },
                            {
                                "index": 1,
                                "main_folder": "Software and Drivers",
                                "subfolder": "GPU Drivers",
                                "clean_filename": "Ignored Name",
                            },
                        ],
                    },
                )
                self.assertEqual(plan_res.status_code, 200)
                plan_items = plan_res.json()["items"]
                self.assertEqual(
                    plan_items[0]["proposed_filename"],
                    f"{now_year}-05-12 Ceremony Stage.jpg",
                )
                self.assertEqual(
                    plan_items[1]["proposed_filename"],
                    "nvidia_driver_560.81_setup.exe",
                )

                unconfirmed = client.post(
                    "/api/drive/apply",
                    json={
                        "confirmed": False,
                        "root_id": "root_id",
                        "selected_items": [plan_items[0]],
                    },
                )
                self.assertEqual(unconfirmed.status_code, 400)

                # Apply ONLY the first checked file (f1), skipping f2
                apply_res = client.post(
                    "/api/drive/apply",
                    json={
                        "confirmed": True,
                        "root_id": "root_id",
                        "root_existing_names": [],
                        "folders": [],
                        "selected_items": [plan_items[0]],
                    },
                )
                self.assertEqual(apply_res.status_code, 200)
                self.assertEqual(apply_res.json()["applied_count"], 1)
                self.assertEqual(len(mock_apply.call_args.args[2]), 1)
                self.assertEqual(mock_apply.call_args.args[2][0].file_id, "f1")
                mock_flatten.assert_called_once()

    def test_load_web_config_rejects_invalid_scope_mode(self) -> None:
        with patch.dict(os.environ, {"SCOPE_MODE": "invalid"}, clear=False):
            with self.assertRaises(ValueError):
                web_app.load_web_config()

    def test_public_apply_passes_scope_mode_public_to_flatten(self) -> None:
        cfg = _make_config(scope_mode="public")
        mock_service = MagicMock()

        with (
            patch.object(web_app, "load_web_config", return_value=cfg),
            patch.object(web_app, "_build_drive_service", return_value=mock_service),
            patch.object(od, "flatten_to_root", return_value=(0, 0)) as mock_flatten,
            patch.object(od, "apply_phase2_organization", return_value=1),
        ):
            with TestClient(web_app.app) as client:
                _sign_in_test_client(client, cfg)
                res = client.post(
                    "/api/drive/apply",
                    json={
                        "confirmed": True,
                        "root_id": "root_id",
                        "root_existing_names": [],
                        "folders": [
                            {
                                "folder_id": "fld_1",
                                "name": "Picked",
                                "parent_ids": ["root_id"],
                                "folder_path": "Picked",
                                "depth": 1,
                                "can_trash": True,
                            }
                        ],
                        "selected_items": [
                            {
                                "file_id": "f1",
                                "original_filename": "notes.txt",
                                "original_folder_path": "Picked",
                                "flattened_root_filename": "notes.txt",
                                "proposed_main_folder": "Personal and Admin",
                                "proposed_subfolder": "",
                                "proposed_filename": "notes.txt",
                                "renamed": False,
                                "mime_type": "text/plain",
                                "created_date": "2026-10-01",
                                "size_bytes": 42,
                                "can_move": True,
                                "can_rename": True,
                                "parent_ids": ["fld_1"],
                                "is_in_root": False,
                            }
                        ],
                    },
                )
                self.assertEqual(res.status_code, 200)
                self.assertEqual(res.json()["trashed_folder_count"], 0)
                self.assertEqual(mock_flatten.call_args.kwargs["scope_mode"], "public")


if __name__ == "__main__":
    unittest.main()
