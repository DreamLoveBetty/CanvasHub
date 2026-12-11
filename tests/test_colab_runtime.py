"""Offline unit and integration regression tests for backend.colab_runtime."""
from __future__ import annotations

from dataclasses import dataclass
import enum
import hashlib
import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from backend.colab_runtime import ColabRuntimeManager, sdk_availability, deployer
from backend.colab_runtime.accounts import ColabAccountVault
from backend.colab_runtime.keepalive import ColabKeepaliveWorker
from backend.colab_runtime.sdk import require_sdk
from backend.routes.colab_runtime_routes import create_router
from backend.server import _sanitize_system_settings_patch
from backend.services.easycolab_h3_generation import EasyColabH3Service
from backend.services.system_settings import _collect_system_diagnostics, _collect_system_settings


class _FakeAccelerator(enum.Enum):
    G4 = "G4"
    H100 = "H100"
    A100 = "A100"
    L4 = "L4"
    T4 = "T4"


class _FakeVariant(enum.Enum):
    GPU = "GPU"


class _FakeShape(enum.Enum):
    STANDARD = 0
    HIGH_RAM = 1


class _FakeColabRequestError(RuntimeError):
    def __init__(self, msg: str, status_code: int = 500):
        super().__init__(msg)
        self.status_code = status_code


class _FakeTooManyAssignmentsError(RuntimeError):
    pass


@dataclass
class _FakeProxyInfo:
    token: str = "proxy-tok-1"
    url: str = "https://mock-proxy.colab.test"
    _exp: float = 0.0

    def expires_at(self) -> float:
        return self._exp or (time.time() + 3600.0)


@dataclass
class _FakeSessionState:
    name: str = "canvashub"
    token: str = "proxy-tok-1"
    url: str = "https://mock-proxy.colab.test"
    endpoint: str = "m-s-endpoint-1"
    token_expires_at: float = 0.0
    kernel_id: str | None = None
    session_id: str | None = None
    variant: str = "GPU"
    accelerator: str = "G4"
    machine_shape: str = "HIGH_RAM"


@dataclass
class _FakeAssignment:
    endpoint: str
    accelerator: _FakeAccelerator
    machine_shape: _FakeShape = _FakeShape.HIGH_RAM
    runtime_proxy_info: _FakeProxyInfo = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.runtime_proxy_info is None:
            self.runtime_proxy_info = _FakeProxyInfo()


class _FakeCreds:
    def __init__(
        self,
        *,
        token: str = "ya29.fake-access",
        refresh_token: str = "1//fake-refresh",
        expired: bool = False,
        valid: bool = True,
    ):
        self.token = token
        self.refresh_token = refresh_token
        self.expired = expired
        self.valid = valid
        self.refresh_calls = 0

    def refresh(self, _request) -> None:
        self.refresh_calls += 1
        self.expired = False
        self.valid = True
        self.token = f"ya29.refreshed-{self.refresh_calls}"

    def to_json(self) -> str:
        return json.dumps(
            {
                "token": self.token,
                "refresh_token": self.refresh_token,
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "fake-client-id",
                "client_secret": "fake-client-secret",
                "scopes": ["openid", "email"],
            }
        )


def _make_fake_sdk(creds_holder: dict[str, _FakeCreds] | None = None):
    holder = creds_holder if creds_holder is not None else {}

    class _FakeCredentialsCls:
        @staticmethod
        def from_authorized_user_file(path: str, _scopes) -> _FakeCreds:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            return _FakeCredentialsCls.from_authorized_user_info(data, _scopes)

        @staticmethod
        def from_authorized_user_info(info: dict, _scopes) -> _FakeCreds:
            email_hint = str(info.get("email_hint") or info.get("refresh_token") or "default")
            if email_hint in holder:
                return holder[email_hint]
            return _FakeCreds(
                token=str(info.get("token") or "ya29.fake"),
                refresh_token=str(info.get("refresh_token") or "1//fake"),
                expired=bool(info.get("expired", False)),
                valid=bool(info.get("valid", True)),
            )

    class _FakeFlow:
        def __init__(self):
            self.redirect_uri = ""
            self.code_verifier = "pkce-verifier-1"
            self.oauth2session = type("_Sess", (), {"proxies": {}})()
            self.fetched_code = None
            self.credentials = _FakeCreds()

        @classmethod
        def from_client_config(cls, _cfg, _scopes):
            return cls()

        def authorization_url(self, **_kwargs):
            return "https://accounts.google.com/o/oauth2/auth?client_id=test-cid&state=abc", "abc"

        def fetch_token(self, code: str):
            self.fetched_code = code
            self.credentials = _FakeCreds(token=f"ya29.for-{code}", refresh_token=f"1//for-{code}")

    return type(
        "_FakeSdk",
        (),
        {
            "PUBLIC_SCOPES": ["openid", "email"],
            "REMOTE_REDIRECT_URI": "https://sdk.cloud.google.com/applicationdefaultauthcode.html",
            "Accelerator": _FakeAccelerator,
            "Variant": _FakeVariant,
            "Shape": _FakeShape,
            "ColabRequestError": _FakeColabRequestError,
            "TooManyAssignmentsError": _FakeTooManyAssignmentsError,
            "get_status_code": staticmethod(lambda err: getattr(err, "status_code", None)),
            "SessionState": _FakeSessionState,
            "Credentials": _FakeCredentialsCls,
            "GoogleAuthRequest": lambda session=None: session,
            "InstalledAppFlow": _FakeFlow,
        },
    )


class ColabRuntimeSdkTests(unittest.TestCase):
    def test_sdk_availability_reports_expected_keys(self):
        info = sdk_availability()
        self.assertIn("available", info)
        self.assertIn("missing", info)
        self.assertIn("install_hint", info)
        self.assertIn("version", info)
        if info["available"]:
            syms = require_sdk()
            self.assertEqual(syms.Accelerator.G4.value, "G4")
            self.assertTrue(syms.REMOTE_REDIRECT_URI.startswith("https://"))


class ColabAccountVaultTests(unittest.TestCase):
    def test_oauth_flow_refresh_switch_delete_and_zero_secret_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = ColabAccountVault(root)
            fake_sdk = _make_fake_sdk()

            class _FakeClient:
                def get_consumption_user_info(self):
                    return type("_Info", (), {"paid_compute_units_balance": 95.5, "consumption_rate_hourly": 0.0, "assignments_count": 0})()

                def list_assignments(self):
                    return []

            with (
                mock.patch("backend.colab_runtime.accounts.require_sdk", return_value=fake_sdk),
                mock.patch("backend.colab_runtime.accounts.load_oauth_client_config", return_value={"installed": {"client_id": "cid"}}),
                mock.patch("backend.colab_runtime.accounts._fetch_userinfo_email", return_value="Alice@Example.com"),
                mock.patch("backend.colab_runtime.accounts.build_colab_client", return_value=_FakeClient()),
            ):
                started = vault.start_oauth()
                self.assertTrue(started["ok"])
                self.assertTrue(started["authorize_url"].startswith("https://accounts.google.com/"))

                finished = vault.finish_oauth(
                    started["session_id"],
                    "https://sdk.cloud.google.com/applicationdefaultauthcode.html?code=code-xyz-9&scope=openid",
                )
                self.assertTrue(finished["ok"])
                self.assertEqual(finished["email"], "Alice@Example.com")

            accounts = vault.list_accounts()
            self.assertEqual(len(accounts), 1)
            self.assertEqual(accounts[0]["paid_balance"], 95.5)
            serialized = json.dumps(accounts)
            self.assertNotIn("refresh_token", serialized)
            self.assertNotIn("client_secret", serialized)

            # Verify 0600 permissions on stored token file.
            token_files = [p for p in vault.accounts_dir.glob("*.json") if p.name != "index.json"]
            self.assertEqual(len(token_files), 1)
            if os.name == "posix":
                self.assertEqual(token_files[0].stat().st_mode & 0o777, 0o600)

            # Expired token refreshes and persists back into the vault file.
            raw = json.loads(token_files[0].read_text(encoding="utf-8"))
            raw["expired"] = True
            token_files[0].write_text(json.dumps(raw), encoding="utf-8")
            with mock.patch("backend.colab_runtime.accounts.require_sdk", return_value=fake_sdk):
                email, creds = vault.load_credentials("alice@example.com")
            self.assertEqual(email, "Alice@Example.com")
            self.assertEqual(creds.refresh_calls, 1)
            persisted = json.loads(token_files[0].read_text(encoding="utf-8"))
            self.assertTrue(str(persisted["token"]).startswith("ya29.refreshed-1"))

            # Add second account, switch active, then delete original.
            vault.save_account_token("bob@example.com", _FakeCreds(refresh_token="1//bob").to_json(), set_active=False)
            self.assertEqual(vault.switch_account("bob@example.com"), "bob@example.com")
            self.assertEqual(vault.get_active_email(), "bob@example.com")
            remaining_active = vault.remove_account("bob@example.com")
            self.assertEqual(remaining_active, "Alice@Example.com")

    def test_import_local_colab_cli_readonly_and_concurrent_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cli_dir = root / "fake_colab_cli"
            (cli_dir / "accounts").mkdir(parents=True)

            tok_a = {"token": "t-a", "refresh_token": "r-a", "client_id": "c", "client_secret": "s"}
            tok_b = {"token": "t-b", "refresh_token": "r-b", "client_id": "c", "client_secret": "s"}
            (cli_dir / "accounts" / "hash_a.json").write_text(json.dumps(tok_a), encoding="utf-8")
            (cli_dir / "accounts" / "hash_a_profile.json").write_text(json.dumps({"email": "one@example.com"}), encoding="utf-8")
            (cli_dir / "accounts" / "index.json").write_text(
                json.dumps(
                    {
                        "active_email": "one@example.com",
                        "accounts": {
                            "one@example.com": {"email": "one@example.com", "token_file": "hash_a.json"},
                        },
                    }
                ),
                encoding="utf-8",
            )
            (cli_dir / "token.json").write_text(json.dumps(tok_b), encoding="utf-8")
            (cli_dir / "account_profile.json").write_text(json.dumps({"email": "two@example.com"}), encoding="utf-8")

            before_index = (cli_dir / "accounts" / "index.json").read_text(encoding="utf-8")
            vault = ColabAccountVault(root / "vault")
            fake_sdk = _make_fake_sdk()

            def _fake_probe(creds, proxies=None):
                time.sleep(0.02)
                bal = 42.0 if creds.refresh_token == "r-a" else 18.0
                return {
                    "paid_balance": bal,
                    "burn_rate_hourly": 3.5 if bal > 20 else 0.0,
                    "active_assignments": 1 if bal > 20 else 0,
                    "accelerators": ["G4"] if bal > 20 else [],
                    "status_ok": True,
                    "error": None,
                }

            with (
                mock.patch("backend.colab_runtime.accounts.require_sdk", return_value=fake_sdk),
                mock.patch("backend.colab_runtime.accounts.sdk_availability", return_value={"available": True}),
                mock.patch.object(ColabAccountVault, "_probe_credentials", side_effect=_fake_probe),
            ):
                imported = vault.import_local_colab_cli_accounts(source_root=cli_dir)

            self.assertEqual(imported["imported_count"], 2)
            self.assertEqual(set(imported["imported_emails"]), {"one@example.com", "two@example.com"})
            self.assertEqual(vault.get_active_email(), "one@example.com")
            self.assertEqual((cli_dir / "accounts" / "index.json").read_text(encoding="utf-8"), before_index)

            by_email = {item["email"]: item for item in vault.list_accounts()}
            self.assertEqual(by_email["one@example.com"]["paid_balance"], 42.0)
            self.assertEqual(by_email["two@example.com"]["paid_balance"], 18.0)

    def test_finish_oauth_relaxes_scope_change_warning_and_validates_colaboratory_scope(self):
        if not sdk_availability()["available"]:
            self.skipTest("google-colab-cli SDK unavailable")

        with tempfile.TemporaryDirectory() as tmp:
            vault = ColabAccountVault(Path(tmp))

            class _FakeClient:
                def get_consumption_user_info(self):
                    return type("_Info", (), {"paid_compute_units_balance": 12.5, "consumption_rate_hourly": 0.0, "assignments_count": 0})()

                def list_assignments(self):
                    return []

            class _FakeTokenResp:
                status_code = 200
                headers = {"Content-Type": "application/json"}

                def __init__(self, payload: dict):
                    self.text = json.dumps(payload)
                    self.request = type("_Req", (), {"url": "https://oauth2.googleapis.com/token", "headers": {}, "body": ""})()

            scope_responses = [
                # Subset / reordered scopes (missing drive.file + extra scope, still includes colaboratory).
                {
                    "access_token": "ya29.relaxed",
                    "expires_in": 3599,
                    "refresh_token": "1//relaxed",
                    "scope": "https://www.googleapis.com/auth/userinfo.email openid https://www.googleapis.com/auth/colaboratory https://www.googleapis.com/auth/userinfo.profile https://www.googleapis.com/auth/drive.appdata",
                    "token_type": "Bearer",
                },
                # Missing core colaboratory scope.
                {
                    "access_token": "ya29.nocolab",
                    "expires_in": 3599,
                    "refresh_token": "1//nocolab",
                    "scope": "openid https://www.googleapis.com/auth/userinfo.email",
                    "token_type": "Bearer",
                },
            ]

            prev_relax = os.environ.get("OAUTHLIB_RELAX_TOKEN_SCOPE")
            os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "custom-prev"
            try:
                with (
                    mock.patch("requests_oauthlib.OAuth2Session.request", side_effect=[_FakeTokenResp(scope_responses[0]), _FakeTokenResp(scope_responses[1])]),
                    mock.patch("backend.colab_runtime.accounts._fetch_userinfo_email", return_value="relax@example.com"),
                    mock.patch("backend.colab_runtime.accounts.build_colab_client", return_value=_FakeClient()),
                ):
                    s1 = vault.start_oauth()
                    res = vault.finish_oauth(s1["session_id"], "4/0Arelax_code")
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["email"], "relax@example.com")
                    self.assertEqual(os.environ.get("OAUTHLIB_RELAX_TOKEN_SCOPE"), "custom-prev")

                    s2 = vault.start_oauth()
                    with self.assertRaises(ValueError) as ctx:
                        vault.finish_oauth(s2["session_id"], "4/0Anocolab_code")
                    self.assertIn("colaboratory", str(ctx.exception))
                    self.assertEqual(len(vault.list_accounts()), 1)
            finally:
                if prev_relax is None:
                    os.environ.pop("OAUTHLIB_RELAX_TOKEN_SCOPE", None)
                else:
                    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = prev_relax

    def test_finish_oauth_code_parsing_and_id_token_email_fallback(self):
        import base64
        import requests
        from backend.colab_runtime.accounts import _extract_oauth_code

        self.assertEqual(_extract_oauth_code("code=4/0Aabc123"), "4/0Aabc123")
        self.assertEqual(_extract_oauth_code("  '4%2F0Aencoded_code'  "), "4/0Aencoded_code")
        self.assertEqual(
            _extract_oauth_code("https://sdk.cloud.google.com/applicationdefaultauthcode.html?state=s&code=4%2F0Aurlcode"),
            "4/0Aurlcode",
        )

        payload_b64 = base64.urlsafe_b64encode(json.dumps({"email": "jwt-fallback@example.com"}).encode("utf-8")).decode("ascii").rstrip("=")
        fake_jwt = f"eyJhbGciOiJSUzI1NiJ9.{payload_b64}.c2ln"

        with tempfile.TemporaryDirectory() as tmp:
            vault = ColabAccountVault(Path(tmp))
            fake_sdk = _make_fake_sdk()

            orig_fetch = fake_sdk.InstalledAppFlow.fetch_token

            def _fetch_with_id_token(self_flow, code: str):
                orig_fetch(self_flow, code)
                self_flow.credentials.id_token = fake_jwt

            class _FakeClient:
                def get_consumption_user_info(self):
                    return type("_Info", (), {"paid_compute_units_balance": 5.0, "consumption_rate_hourly": 0.0, "assignments_count": 0})()

                def list_assignments(self):
                    return []

            with (
                mock.patch("backend.colab_runtime.accounts.require_sdk", return_value=fake_sdk),
                mock.patch.object(fake_sdk.InstalledAppFlow, "fetch_token", _fetch_with_id_token),
                mock.patch("backend.colab_runtime.accounts.load_oauth_client_config", return_value={"installed": {"client_id": "cid"}}),
                mock.patch("backend.colab_runtime.accounts._fetch_userinfo_email", side_effect=requests.exceptions.ConnectionError("dns fail")),
                mock.patch("backend.colab_runtime.accounts.build_colab_client", return_value=_FakeClient()),
            ):
                started = vault.start_oauth()
                finished = vault.finish_oauth(started["session_id"], "4%2F0Aencoded_for_jwt")
                self.assertTrue(finished["ok"])
                self.assertEqual(finished["email"], "jwt-fallback@example.com")

    def test_finish_oauth_maps_oauth_and_network_errors_in_router(self):
        import requests

        class _FakeInvalidGrant(Exception):
            error = "invalid_grant"
            description = "Bad Request"

        with tempfile.TemporaryDirectory() as tmp:
            vault = ColabAccountVault(Path(tmp))
            fake_sdk = _make_fake_sdk()

            class _VaultMgr:
                def start_oauth(self):
                    return vault.start_oauth()

                def finish_oauth(self, session_id: str, code: str):
                    return vault.finish_oauth(session_id, code)

            class _FakeHandler:
                def __init__(self, body=None):
                    self.path = "/api/colab/oauth/finish"
                    self._body = body or {}
                    self.responses: list[tuple[int, dict]] = []

                def require_auth(self):
                    return True

                def read_json_body(self, max_bytes=0):
                    return self._body

                def send_json(self, payload, status=200):
                    self.responses.append((status, payload))

            router = create_router(_VaultMgr())

            with (
                mock.patch("backend.colab_runtime.accounts.require_sdk", return_value=fake_sdk),
                mock.patch("backend.colab_runtime.accounts.load_oauth_client_config", return_value={"installed": {"client_id": "cid"}}),
            ):
                s1 = vault.start_oauth()
                with mock.patch.object(fake_sdk.InstalledAppFlow, "fetch_token", side_effect=_FakeInvalidGrant("invalid_grant")):
                    h1 = _FakeHandler({"session_id": s1["session_id"], "code": "4/0Abad"})
                    self.assertTrue(router.dispatch(h1, "POST", "/api/colab/oauth/finish"))
                    self.assertEqual(h1.responses[0][0], 400)
                    self.assertIn("授权码无效", h1.responses[0][1]["error"])

                s2 = vault.start_oauth()
                with mock.patch.object(fake_sdk.InstalledAppFlow, "fetch_token", side_effect=requests.exceptions.ProxyError("proxy down")):
                    h2 = _FakeHandler({"session_id": s2["session_id"], "code": "4/0Aproxy"})
                    self.assertTrue(router.dispatch(h2, "POST", "/api/colab/oauth/finish"))
                    self.assertEqual(h2.responses[0][0], 503)
                    self.assertIn("代理", h2.responses[0][1]["error"])

            class _CrashMgr:
                def finish_oauth(self, _sid: str, _code: str):
                    raise KeyError("boom")

            crash_router = create_router(_CrashMgr())
            h3 = _FakeHandler({"session_id": "s", "code": "c"})
            with self.assertLogs("backend.routes.colab_runtime_routes", level="ERROR") as logs:
                self.assertTrue(crash_router.dispatch(h3, "POST", "/api/colab/oauth/finish"))
            self.assertEqual(h3.responses[0][0], 502)
            self.assertIn("KeyError", h3.responses[0][1]["error"])
            self.assertTrue(any("Colab runtime route error" in line for line in logs.output))


class ColabDeployerTests(unittest.TestCase):
    def test_ensure_server_assets_custom_dir_and_sha256_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            custom = root / "custom"
            custom.mkdir()
            with self.assertRaises(ValueError):
                deployer.ensure_server_assets(root / "cache", custom_dir=str(custom))

            (custom / "app.py").write_text("# app", encoding="utf-8")
            (custom / "runtime_auth.py").write_text("# auth", encoding="utf-8")
            res_custom = deployer.ensure_server_assets(root / "cache", custom_dir=str(custom))
            self.assertEqual(res_custom["source"], "custom_dir")

            app_bytes = b"print('pinned-app')\n"
            auth_bytes = b"print('pinned-auth')\n"
            fake_lock = {
                "source": {
                    "repo": "vanch007/easycolab",
                    "revision": "8a08b3bd5dd088bb155c7a7ae565a91d5a6c5575",
                    "raw_base_url": "https://example.test/raw",
                    "files": {
                        "app.py": {"sha256": hashlib.sha256(app_bytes).hexdigest()},
                        "runtime_auth.py": {"sha256": hashlib.sha256(auth_bytes).hexdigest()},
                    },
                }
            }

            class _FakeStreamResp:
                def __init__(self, payload: bytes):
                    self.payload = payload

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def raise_for_status(self):
                    return None

                def iter_content(self, chunk_size=1024):
                    yield self.payload

            def _fake_get(url, **_kwargs):
                return _FakeStreamResp(app_bytes if url.endswith("/app.py") else auth_bytes)

            with (
                mock.patch.object(deployer, "load_assets_lock", return_value=fake_lock),
                mock.patch("backend.colab_runtime.deployer.requests.get", side_effect=_fake_get),
            ):
                assets = deployer.ensure_server_assets(root / "cache")
                self.assertEqual(assets["source"], "pinned_cache")
                self.assertEqual(assets["app_py"].read_bytes(), app_bytes)

            # Corrupt file triggers mismatch error when re-downloaded bytes don't match hash.
            (root / "cache" / "app.py").write_bytes(b"corrupted")
            with (
                mock.patch.object(deployer, "load_assets_lock", return_value=fake_lock),
                mock.patch(
                    "backend.colab_runtime.deployer.requests.get",
                    side_effect=lambda url, **_k: _FakeStreamResp(b"bad-bytes" if url.endswith("/app.py") else auth_bytes),
                ),
            ):
                with self.assertRaisesRegex(RuntimeError, "校验失败"):
                    deployer.ensure_server_assets(root / "cache")
            self.assertEqual(list((root / "cache").glob("*.part")), [])

    def test_upload_stages_password_without_inlining_and_recover_tunnel(self):
        pw = deployer.generate_management_password()
        self.assertRegex(pw, r"^[A-Za-z0-9_-]{24,256}$")

        uploads: list[tuple[str, bytes]] = []
        executed_codes: list[str] = []

        class _FakeContents:
            def upload(self, local_path: str, remote_path: str):
                uploads.append((remote_path, Path(local_path).read_bytes()))

        sess = _FakeSessionState()
        with tempfile.TemporaryDirectory() as tmp:
            app_p = Path(tmp) / "app.py"
            auth_p = Path(tmp) / "runtime_auth.py"
            app_p.write_text("# app", encoding="utf-8")
            auth_p.write_text("# auth", encoding="utf-8")

            def _fake_exec(_sess, code: str, **_kwargs):
                executed_codes.append(code)
                if "PROBE_MISS" in code:
                    return [{"text": "RECOVER_URL:https://old-tunnel.gradio.live\n"}]
                return [{"text": "WAKE_URL:https://fresh-tunnel.gradio.live\n"}]

            with (
                mock.patch("backend.colab_runtime.deployer.build_contents_client", return_value=_FakeContents()),
                mock.patch("backend.colab_runtime.deployer._execute_on_runtime", side_effect=_fake_exec),
            ):
                url = deployer.upload_and_start_server(sess, app_p, auth_p, management_password=pw, idle_timeout_minutes=15)
                self.assertEqual(url, "https://fresh-tunnel.gradio.live")
                self.assertNotIn(pw, executed_codes[-1])
                pw_uploads = [data for path, data in uploads if ".canvashub-mgmt-" in path]
                self.assertEqual(len(pw_uploads), 1)
                self.assertEqual(pw_uploads[0].decode("ascii"), pw)

                # Case A: healthy tunnel + matching password -> reused without restarting app.py.
                exec_before = len(executed_codes)
                with mock.patch("backend.colab_runtime.deployer._check_tunnel_auth_ok", return_value=True):
                    r_url, r_pw, reused = deployer.recover_running_tunnel(
                        sess, app_p, auth_p, stored_password=pw, new_password="new-pw-" + pw
                    )
                self.assertTrue(reused)
                self.assertEqual(r_url, "https://old-tunnel.gradio.live")
                self.assertEqual(r_pw, pw)
                self.assertEqual(len(executed_codes), exec_before + 1)

                # Case B: tunnel auth failed -> hot restart only app.py with new password.
                with mock.patch("backend.colab_runtime.deployer._check_tunnel_auth_ok", return_value=False):
                    r_url2, r_pw2, reused2 = deployer.recover_running_tunnel(
                        sess, app_p, auth_p, stored_password=pw, new_password="new-pw-" + pw
                    )
                self.assertFalse(reused2)
                self.assertEqual(r_url2, "https://fresh-tunnel.gradio.live")
                self.assertEqual(r_pw2, "new-pw-" + pw)

                # Case C: trycloudflare fallback URL works cleanly & WAKE_ERROR_JSON forwards traceback logs.
                logs: list[str] = []

                def _cf_exec(_sess, _code: str, **_kwargs):
                    return [{"text": "WAKE_URL:https://quick-fallback-demo.trycloudflare.com\n"}]

                with mock.patch("backend.colab_runtime.deployer._execute_on_runtime", side_effect=_cf_exec):
                    cf_url = deployer.upload_and_start_server(sess, app_p, auth_p, management_password=pw, on_log=logs.append)
                self.assertEqual(cf_url, "https://quick-fallback-demo.trycloudflare.com")

                err_logs: list[str] = []
                err_payload = json.dumps({
                    "reason": "云端服务进程提前退出 (code=1)",
                    "exit_code": 1,
                    "tail": "line1\n  File tunneling.py, in _read_url_from_tunnel_stream\nValueError: failed to create share link",
                })
                with mock.patch(
                    "backend.colab_runtime.deployer._execute_on_runtime",
                    return_value=[{"text": f"WAKE_ERROR_JSON:{err_payload}\n"}],
                ):
                    with self.assertRaisesRegex(RuntimeError, r"云端服务进程提前退出 \(code=1\)：ValueError: failed to create share link"):
                        deployer.upload_and_start_server(sess, app_p, auth_p, management_password=pw, on_log=err_logs.append)
                self.assertTrue(any("_read_url_from_tunnel_stream" in ln for ln in err_logs))

    def test_execute_on_runtime_watchdog_timeout_cancel_and_stream_logs(self):
        # 1. Timeout watchdog unblocks a hung KernelWebSocketClient without busy-looping and does not retry.
        calls_timeout = []

        class _FakeWsTimeout:
            def __init__(self):
                self.connection_ready = threading.Event()
                self.connection_ready.set()
                self._message_received = threading.Event()

        class _FakeRuntimeTimeout:
            def __init__(self, *_a, **_kw):
                self._ws = _FakeWsTimeout()
                self._kernel_client = type(
                    "_KC", (), {"_manager": type("_Mgr", (), {"client": self._ws})()}
                )()
                self.stopped = 0

            def execute_code(self, _code, **kwargs):
                calls_timeout.append(kwargs.get("timeout"))
                # Wait until _abort_runtime unblocks us.
                assert self._ws._message_received.wait(timeout=3.0)
                assert not self._ws.connection_ready.is_set()
                raise RuntimeError("Connection was lost.")

            def stop(self, shutdown_kernel=False):
                self.stopped += 1

        fake_sdk_t = type("_SdkT", (), {"ColabRuntime": _FakeRuntimeTimeout})
        sess_t = _FakeSessionState(kernel_id="saved-kid", session_id="saved-sid")
        with mock.patch("backend.colab_runtime.deployer.require_sdk", return_value=fake_sdk_t):
            with self.assertRaisesRegex(TimeoutError, "执行超时"):
                deployer._execute_on_runtime(sess_t, "print('slow')", timeout=0.3)
        self.assertEqual(len(calls_timeout), 1)
        self.assertGreaterEqual(calls_timeout[0], 600.0)

        # 2. cancel_event aborts immediately and does not retry even with saved kernel_id.
        calls_cancel = []
        cancel_ev = threading.Event()

        class _FakeRuntimeCancel:
            def __init__(self, *_a, **_kw):
                self._ws = _FakeWsTimeout()
                self._kernel_client = type(
                    "_KC", (), {"_manager": type("_Mgr", (), {"client": self._ws})()}
                )()

            def execute_code(self, _code, **_kwargs):
                calls_cancel.append(1)
                cancel_ev.set()
                assert self._ws._message_received.wait(timeout=3.0)
                raise RuntimeError("Connection was lost.")

            def stop(self, shutdown_kernel=False):
                pass

        fake_sdk_c = type("_SdkC", (), {"ColabRuntime": _FakeRuntimeCancel})
        with mock.patch("backend.colab_runtime.deployer.require_sdk", return_value=fake_sdk_c):
            with self.assertRaisesRegex(RuntimeError, "已取消唤醒"):
                deployer._execute_on_runtime(sess_t, "print('cancel')", timeout=30.0, cancel_event=cancel_ev)
        self.assertEqual(len(calls_cancel), 1)

        # 3. Streaming output_hook forwards step logs line-by-line while stripping protocol lines.
        streamed = []

        class _FakeRuntimeStream:
            def __init__(self, *_a, **_kw):
                pass

            def execute_code(self, _code, **kwargs):
                hook = kwargs["output_hook"]
                hook({"output_type": "stream", "text": "[部署 1/4] 正在安装"})
                hook({"output_type": "stream", "text": " nginx-light...\nWAKE_URL:https://ok.gradio.live\n[CanvasHub] 就绪"})
                return [{"text": "WAKE_URL:https://ok.gradio.live\n"}]

            def stop(self, shutdown_kernel=False):
                pass

        fake_sdk_s = type("_SdkS", (), {"ColabRuntime": _FakeRuntimeStream})
        sess_s = _FakeSessionState(kernel_id=None, session_id=None)
        with mock.patch("backend.colab_runtime.deployer.require_sdk", return_value=fake_sdk_s):
            deployer._execute_on_runtime(sess_s, "print(1)", timeout=10.0, on_output=streamed.append)
        self.assertEqual(streamed, ["[部署 1/4] 正在安装 nginx-light...", "[CanvasHub] 就绪"])

    def test_remote_boot_and_hot_restart_scripts_avoid_apt_and_support_uv(self):
        import ast

        ast.parse(deployer._CANVASHUB_LAUNCHER_PY)
        self.assertIn("_guard_torchaudio_abi", deployer._CANVASHUB_LAUNCHER_PY)
        prelude = "ADMIN_STAGE = '/tmp/pw'\nINITIAL_IDLE_MINUTES = 20\nLAUNCHER_SRC = ''\n"
        for script in (deployer._FULL_BOOT_SCRIPT, deployer._HOT_RESTART_SCRIPT):
            ast.parse(prelude + script)
            self.assertNotIn("apt-get", script)
            self.assertNotIn("nginx-light", script)
            self.assertIn("stdin=subprocess.DEVNULL", script)
            self.assertIn("uv", script)
            self.assertIn('"-P"', script)
            self.assertIn("only-if-needed", script)
            self.assertIn("DiffSynth-Studio", script)
            self.assertIn("[部署 3/3]", script)

    def test_pip_install_helper_scopes_uv_upgrades_and_guard_torchaudio_fallback(self):
        import ast
        import re as _re
        import shutil
        import subprocess
        import sys as _sys
        import types

        # 1. Verify _pip_install uses -P <pkg> (never bare -U) on uv and skips torch/torchvision/torchaudio.
        env_tree = ast.parse(deployer._ENSURE_ENV_SCRIPT)
        pip_fn = next(n for n in env_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_pip_install")
        mod_ast = ast.Module(body=[pip_fn], type_ignores=[])
        ast.fix_missing_locations(mod_ast)

        recorded_cmds = []

        class _FakeProc:
            def __init__(self, rc):
                self.returncode = rc

        def _fake_run(cmd, **_kw):
            recorded_cmds.append(cmd)
            return _FakeProc(1 if cmd[0] == "/usr/bin/uv" and "fail-uv" in cmd else 0)

        ns = {
            "re": _re,
            "sys": _sys,
            "ENV": {},
            "_uv_bin": "/usr/bin/uv",
            "subprocess": type("_SP", (), {"run": staticmethod(_fake_run), "DEVNULL": -1}),
        }
        exec(compile(mod_ast, "<ensure_env>", "exec"), ns)
        ns["_pip_install"](["-U", "transformers", "kernels>=0.17.2,<0.18.0", "torch", "torchaudio"], timeout=120)
        uv_cmd = recorded_cmds[0]
        self.assertEqual(uv_cmd[:5], ["/usr/bin/uv", "pip", "install", "--system", "--quiet"])
        self.assertNotIn("-U", uv_cmd[: uv_cmd.index("transformers")])
        self.assertIn("-P", uv_cmd)
        self.assertIn("transformers", uv_cmd)
        self.assertIn("kernels", uv_cmd)
        p_targets = [uv_cmd[i + 1] for i, tok in enumerate(uv_cmd[:-1]) if tok == "-P"]
        self.assertEqual(p_targets, ["transformers", "kernels"])

        ns["_pip_install"](["-U", "fail-uv"], timeout=60)
        pip_fallback_cmd = recorded_cmds[-1]
        self.assertIn("--upgrade-strategy", pip_fallback_cmd)
        self.assertIn("only-if-needed", pip_fallback_cmd)

        # 2. Verify _guard_torchaudio_abi catches RuntimeError and installs _DisabledTorchAudioFinder on wheel failure.
        launcher_tree = ast.parse(deployer._CANVASHUB_LAUNCHER_PY)
        cls_node = next(n for n in launcher_tree.body if isinstance(n, ast.ClassDef) and n.name == "_DisabledTorchAudioFinder")
        guard_node = next(n for n in launcher_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_guard_torchaudio_abi")
        guard_mod = ast.Module(body=[cls_node, guard_node], type_ignores=[])
        ast.fix_missing_locations(guard_mod)

        orig_meta = list(_sys.meta_path)
        orig_ta = _sys.modules.pop("torchaudio", None)
        orig_torch = _sys.modules.get("torch")

        class _BrokenTaLoader:
            def find_spec(self, fullname, path=None, target=None):
                if fullname == "torchaudio":
                    raise RuntimeError("Detected that PyTorch and TorchAudio were compiled with different CUDA versions")
                return None

        _sys.meta_path.insert(0, _BrokenTaLoader())
        _sys.modules["torch"] = types.SimpleNamespace(__version__="2.10.0+cu132")
        g_ns = {
            "sys": _sys,
            "shutil": types.SimpleNamespace(which=lambda _n: "/usr/bin/uv"),
            "subprocess": types.SimpleNamespace(call=lambda *_a, **_kw: 1, DEVNULL=subprocess.DEVNULL),
        }
        try:
            exec(compile(guard_mod, "<guard>", "exec"), g_ns)
            g_ns["_guard_torchaudio_abi"]()
            with self.assertRaises(ImportError):
                import torchaudio  # noqa: F401
        finally:
            _sys.meta_path[:] = orig_meta
            _sys.modules.pop("torchaudio", None)
            if orig_ta is not None:
                _sys.modules["torchaudio"] = orig_ta
            if orig_torch is not None:
                _sys.modules["torch"] = orig_torch
            else:
                _sys.modules.pop("torch", None)

    def test_launcher_python_authenticated_ingress_proxy(self):
        import ast
        import base64
        import http.client
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import importlib.util
        import socket

        ra_path = Path(__file__).resolve().parent.parent / "components/colab-runtime/server/runtime_auth.py"
        spec = importlib.util.spec_from_file_location("runtime_auth", str(ra_path))
        runtime_auth_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runtime_auth_mod)

        tree = ast.parse(deployer._CANVASHUB_LAUNCHER_PY)
        proxy_fn = next(
            node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_python_authenticated_ingress"
        )
        mod_ast = ast.Module(body=[proxy_fn], type_ignores=[])
        ast.fix_missing_locations(mod_ast)

        import asyncio, contextlib, hmac, re, threading, urllib.error, urllib.request
        ns = {
            "asyncio": asyncio,
            "base64": base64,
            "contextlib": contextlib,
            "hmac": hmac,
            "re": re,
            "threading": threading,
            "urllib": urllib,
            "_ra": runtime_auth_mod,
            "_PW_RE": re.compile(r"^[A-Za-z0-9_-]{24,256}$"),
        }
        exec(compile(mod_ast, "<launcher>", "exec"), ns)
        python_ingress = ns["_python_authenticated_ingress"]

        received: list[dict] = []

        class _BackendHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                received.append({"method": "GET", "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                received.append({"method": "POST", "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "https://bad.origin")
                self.end_headers()
                self.wfile.write(body)

        def _free_port() -> int:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                return int(s.getsockname()[1])

        backend = ThreadingHTTPServer(("127.0.0.1", 0), _BackendHandler)
        bport = backend.server_address[1]
        iport_gradio = _free_port()
        iport_comfy = _free_port()
        srv_thread = threading.Thread(target=backend.serve_forever, daemon=True)
        srv_thread.start()
        pw = "TestPassword_0123456789ABCDEF"
        basic_ok = "Basic " + base64.b64encode(f"easycolab:{pw}".encode("utf-8")).decode("ascii")
        basic_bad = "Basic " + base64.b64encode(b"easycolab:wrong_password_0123456789").decode("ascii")

        try:
            with python_ingress(pw, _ports=((iport_gradio, bport, True), (iport_comfy, _free_port(), False))):
                # 1. Anonymous request -> 401
                conn = http.client.HTTPConnection("127.0.0.1", iport_gradio, timeout=5)
                conn.request("GET", "/minimax_api/status")
                r1 = conn.getresponse()
                r1.read()
                self.assertEqual(r1.status, 401)
                self.assertIn("Basic", r1.getheader("WWW-Authenticate") or "")
                conn.close()

                # 2. Wrong Basic password -> 401
                conn = http.client.HTTPConnection("127.0.0.1", iport_gradio, timeout=5)
                conn.request("GET", "/minimax_api/status", headers={"Authorization": basic_bad})
                r2 = conn.getresponse()
                r2.read()
                self.assertEqual(r2.status, 401)
                conn.close()

                # 3. Sec-Fetch-Site: cross-site -> 403
                conn = http.client.HTTPConnection("127.0.0.1", iport_gradio, timeout=5)
                conn.request("GET", "/minimax_api/status", headers={"Authorization": basic_ok, "Sec-Fetch-Site": "cross-site"})
                r3 = conn.getresponse()
                r3.read()
                self.assertEqual(r3.status, 403)
                conn.close()

                # 4. Mismatched Origin -> 403
                conn = http.client.HTTPConnection("127.0.0.1", iport_gradio, timeout=5)
                conn.request("GET", "/minimax_api/status", headers={"Authorization": basic_ok, "Origin": "https://evil.example"})
                r4 = conn.getresponse()
                r4.read()
                self.assertEqual(r4.status, 403)
                conn.close()

                # 5. Valid Basic Auth POST -> 200, forwards body, strips Authorization & CORS header
                received.clear()
                payload = b'{"model_id":"minimax_h3"}'
                conn = http.client.HTTPConnection("127.0.0.1", iport_gradio, timeout=5)
                conn.request(
                    "POST",
                    "/minimax_api/generate",
                    body=payload,
                    headers={"Authorization": basic_ok, "Content-Type": "application/json"},
                )
                r5 = conn.getresponse()
                r5_body = r5.read()
                self.assertEqual(r5.status, 200)
                self.assertEqual(r5_body, payload)
                self.assertIsNone(r5.getheader("Access-Control-Allow-Origin"))
                self.assertNotIn("authorization", received[-1]["headers"])
                self.assertEqual(received[-1]["headers"].get("x-forwarded-proto"), "https")
                conn.close()

                # 6. Inference path bypasses Basic Auth and preserves Bearer Authorization
                conn = http.client.HTTPConnection("127.0.0.1", iport_gradio, timeout=5)
                conn.request("GET", "/v1/models", headers={"Authorization": "Bearer sk-test-key"})
                r6 = conn.getresponse()
                r6.read()
                self.assertEqual(r6.status, 200)
                self.assertEqual(received[-1]["headers"].get("authorization"), "Bearer sk-test-key")
                conn.close()
        finally:
            backend.shutdown()
            backend.server_close()


class ColabKeepaliveTests(unittest.TestCase):
    def test_idle_timeout_triggers_only_when_not_busy_and_remote_gone(self):
        sess = _FakeSessionState(endpoint="ep-live")
        idle_evt = threading.Event()
        gone_evt = threading.Event()

        class _FakeWs:
            connected = True

            def close(self, timeout=1):
                self.connected = False

        # Busy blocks idle release.
        worker_busy = ColabKeepaliveWorker(
            email="u@example.com",
            session_state=sess,
            load_credentials=lambda em: (em, _FakeCreds()),
            get_proxies=lambda: None,
            get_idle_timeout_minutes=lambda: 1,
            get_last_activity=lambda: time.monotonic() - 1200.0,
            is_busy=lambda: True,
            on_idle_timeout=lambda: idle_evt.set(),
            poll_sleep=0.05,
        )
        with (
            mock.patch.object(ColabKeepaliveWorker, "_refresh_proxy_session", return_value=(None, True)),
            mock.patch("backend.colab_runtime.keepalive._resolve_or_start_kernel", return_value="k-1"),
            mock.patch("backend.colab_runtime.keepalive._open_proxy_ws", return_value=_FakeWs()),
            mock.patch("backend.colab_runtime.keepalive._send_ws_heartbeat", return_value=True),
            mock.patch("backend.colab_runtime.keepalive._drain_ws_frames", return_value=True),
        ):
            worker_busy.start()
            self.assertFalse(idle_evt.wait(0.25))
            worker_busy.stop()

        # Not busy triggers on_idle_timeout immediately when threshold passed.
        worker_idle = ColabKeepaliveWorker(
            email="u@example.com",
            session_state=sess,
            load_credentials=lambda em: (em, _FakeCreds()),
            get_proxies=lambda: None,
            get_idle_timeout_minutes=lambda: 1,
            get_last_activity=lambda: time.monotonic() - 1200.0,
            is_busy=lambda: False,
            on_idle_timeout=lambda: idle_evt.set(),
            poll_sleep=0.05,
        )
        worker_idle.start()
        self.assertTrue(idle_evt.wait(1.5))
        worker_idle.stop()

        # Remote VM vanished triggers on_remote_gone.
        worker_gone = ColabKeepaliveWorker(
            email="u@example.com",
            session_state=sess,
            load_credentials=lambda em: (em, _FakeCreds()),
            get_proxies=lambda: None,
            get_idle_timeout_minutes=lambda: 0,
            get_last_activity=lambda: time.monotonic(),
            is_busy=lambda: False,
            on_remote_gone=lambda: gone_evt.set(),
            poll_sleep=0.05,
        )
        with mock.patch.object(ColabKeepaliveWorker, "_refresh_proxy_session", return_value=(None, False)):
            worker_gone.start()
            self.assertTrue(gone_evt.wait(1.5))
            worker_gone.stop()


class ColabRuntimeManagerTests(unittest.TestCase):
    def _make_manager(self, tmp_dir: Path, cfg: dict | None = None):
        cfg_box = dict(cfg or {"default_gpu": "G4", "idle_timeout_minutes": 20, "persistent_wake": False, "race_accounts": False})
        mgr = ColabRuntimeManager(tmp_dir, get_config=lambda: cfg_box)
        mgr.vault.save_account_token("a1@example.com", _FakeCreds(refresh_token="r1").to_json(), set_active=True)
        return mgr, cfg_box

    def _seed_assets(self, cache_dir: Path) -> dict[str, Path]:
        cache_dir.mkdir(parents=True, exist_ok=True)
        app_p = cache_dir / "app.py"
        auth_p = cache_dir / "runtime_auth.py"
        app_p.write_text("# app", encoding="utf-8")
        auth_p.write_text("# auth", encoding="utf-8")
        return {"app_py": app_p, "runtime_auth_py": auth_p, "source": "pinned_cache", "revision": "rev1"}

    def test_wake_cancel_during_deploy_unassigns_new_orphan_vm(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr, _ = self._make_manager(Path(tmp))
            assets = self._seed_assets(mgr.cache_dir)
            fake_sdk = _make_fake_sdk()
            unassigned: list[str] = []
            assignments_list: list[_FakeAssignment] = []

            class _Client:
                def list_assignments(self):
                    return list(assignments_list)

                def assign(self, _nbh, **_kwargs):
                    a = _FakeAssignment(endpoint="ep-orphan-1", accelerator=_FakeAccelerator.G4)
                    assignments_list.append(a)
                    return type("_AssignRes", (), {"endpoint": "ep-orphan-1", "runtime_proxy_info": a.runtime_proxy_info})()

                def unassign(self, ep: str):
                    unassigned.append(ep)
                    assignments_list[:] = [x for x in assignments_list if x.endpoint != ep]

            client = _Client()
            deploy_entered = threading.Event()
            allow_deploy_finish = threading.Event()

            def _slow_deploy(*_args, **_kwargs):
                deploy_entered.set()
                allow_deploy_finish.wait(timeout=2.0)
                return "https://orphan.gradio.live"

            with (
                mock.patch("backend.colab_runtime.manager.require_sdk", return_value=fake_sdk),
                mock.patch("backend.colab_runtime.accounts.require_sdk", return_value=fake_sdk),
                mock.patch("backend.colab_runtime.manager.sdk_availability", return_value={"available": True, "version": "0.7.5", "missing": [], "install_hint": ""}),
                mock.patch("backend.colab_runtime.manager.build_colab_client", return_value=client),
                mock.patch("backend.colab_runtime.manager.ensure_server_assets", return_value=assets),
                mock.patch("backend.colab_runtime.manager.wait_for_runtime_ready", return_value=True),
                mock.patch("backend.colab_runtime.manager.upload_and_start_server", side_effect=_slow_deploy),
                mock.patch.object(mgr, "_start_keepalive"),
            ):
                mgr.start_wake(gpu="G4", persistent=False)
                self.assertTrue(deploy_entered.wait(timeout=2.0))
                mgr.cancel_wake()
                allow_deploy_finish.set()
                mgr._wake_thread.join(timeout=3.0)

            self.assertEqual(unassigned, ["ep-orphan-1"])
            self.assertIsNone(mgr.active_connection_config())
            status = mgr.status(refresh_live=False)
            self.assertEqual(status["wake"]["phase"], "canceled")

    def test_wake_deploy_failure_auto_releases_new_vm_and_keeps_reused_vm(self):
        # Case 1: Newly allocated VM must be unassigned automatically when deploy/tunnel fails.
        with tempfile.TemporaryDirectory() as tmp:
            mgr, _ = self._make_manager(Path(tmp))
            assets = self._seed_assets(mgr.cache_dir)
            fake_sdk = _make_fake_sdk()
            a = _FakeAssignment(endpoint="ep-new-fail", accelerator=_FakeAccelerator.G4)
            live_eps = []
            unassigned = []

            class _NewVmClient:
                def list_assignments(self):
                    return list(live_eps)

                def assign(self, _nbh, **_kwargs):
                    live_eps.append(a)
                    return type("_AssignRes", (), {"endpoint": "ep-new-fail", "runtime_proxy_info": a.runtime_proxy_info})()

                def unassign(self, ep: str):
                    unassigned.append(ep)
                    live_eps[:] = [x for x in live_eps if x.endpoint != ep]

                def get_consumption_user_info(self):
                    return type(
                        "_Info",
                        (),
                        {
                            "paid_compute_units_balance": 1460.0,
                            "consumption_rate_hourly": 12.5 if live_eps else 0.0,
                            "assignments_count": len(live_eps),
                        },
                    )()

            client = _NewVmClient()
            with (
                mock.patch("backend.colab_runtime.manager.require_sdk", return_value=fake_sdk),
                mock.patch("backend.colab_runtime.accounts.require_sdk", return_value=fake_sdk),
                mock.patch("backend.colab_runtime.accounts.build_colab_client", return_value=client),
                mock.patch("backend.colab_runtime.manager.sdk_availability", return_value={"available": True, "version": "0.7.5", "missing": [], "install_hint": ""}),
                mock.patch("backend.colab_runtime.manager.build_colab_client", return_value=client),
                mock.patch("backend.colab_runtime.manager.ensure_server_assets", return_value=assets),
                mock.patch("backend.colab_runtime.manager.wait_for_runtime_ready", return_value=True),
                mock.patch("backend.colab_runtime.manager.upload_and_start_server", side_effect=RuntimeError("启动超时：tunnel failed")),
            ):
                mgr.start_wake(gpu="G4", persistent=False)
                mgr._wake_thread.join(timeout=3.0)

            self.assertEqual(unassigned, ["ep-new-fail"])
            st = mgr.status(refresh_live=False)
            self.assertEqual(st["state"], "sleeping")
            self.assertEqual(st["total_active_vms"], 0)
            self.assertEqual(st["total_burn_rate_hourly"], 0.0)
            self.assertTrue(any("自动释放新分配的 G4 实例" in line for line in st["wake"]["logs"]))

        # Case 2: Pre-existing reused VM is preserved on reconnect/deploy failure and marked running_detached.
        with tempfile.TemporaryDirectory() as tmp:
            mgr, _ = self._make_manager(Path(tmp))
            assets = self._seed_assets(mgr.cache_dir)
            fake_sdk = _make_fake_sdk()
            a = _FakeAssignment(endpoint="ep-existing-fail", accelerator=_FakeAccelerator.G4)
            unassigned = []

            class _ExistingVmClient:
                def list_assignments(self):
                    return [a]

                def unassign(self, ep: str):
                    unassigned.append(ep)

                def get_consumption_user_info(self):
                    return type("_Info", (), {"paid_compute_units_balance": 1460.0, "consumption_rate_hourly": 12.5, "assignments_count": 1})()

            client = _ExistingVmClient()
            with (
                mock.patch("backend.colab_runtime.manager.require_sdk", return_value=fake_sdk),
                mock.patch("backend.colab_runtime.accounts.require_sdk", return_value=fake_sdk),
                mock.patch("backend.colab_runtime.accounts.build_colab_client", return_value=client),
                mock.patch("backend.colab_runtime.manager.sdk_availability", return_value={"available": True, "version": "0.7.5", "missing": [], "install_hint": ""}),
                mock.patch("backend.colab_runtime.manager.build_colab_client", return_value=client),
                mock.patch("backend.colab_runtime.manager.ensure_server_assets", return_value=assets),
                mock.patch("backend.colab_runtime.manager.wait_for_runtime_ready", return_value=True),
                mock.patch("backend.colab_runtime.manager.upload_and_start_server", side_effect=RuntimeError("启动超时：tunnel failed")),
            ):
                mgr.start_wake(gpu="G4", persistent=False)
                mgr._wake_thread.join(timeout=3.0)

            self.assertEqual(unassigned, [])
            st = mgr.status(refresh_live=False)
            self.assertEqual(st["state"], "running_detached")
            self.assertEqual(st["total_active_vms"], 1)
            self.assertEqual(st["total_burn_rate_hourly"], 12.5)
            self.assertTrue(any("关闭云端主机并释放实例" in line for line in st["wake"]["logs"]))

    def test_multi_account_race_keeps_winner_and_releases_duplicate_loser_vm(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr, _ = self._make_manager(Path(tmp), {"default_gpu": "G4", "idle_timeout_minutes": 15, "persistent_wake": False, "race_accounts": True})
            mgr.vault.save_account_token("a2@example.com", _FakeCreds(refresh_token="r2").to_json(), set_active=False)
            assets = self._seed_assets(mgr.cache_dir)
            fake_sdk = _make_fake_sdk()

            unassigned_by_email: dict[str, list[str]] = {"r1": [], "r2": []}
            active_eps: dict[str, list[_FakeAssignment]] = {"r1": [], "r2": []}

            def _make_client(tag: str, delay: float):
                class _Client:
                    def list_assignments(self):
                        return list(active_eps[tag])

                    def assign(self, _nbh, **_kwargs):
                        time.sleep(delay)
                        ep = f"ep-{tag}"
                        a = _FakeAssignment(endpoint=ep, accelerator=_FakeAccelerator.G4)
                        active_eps[tag].append(a)
                        return type("_AssignRes", (), {"endpoint": ep, "runtime_proxy_info": a.runtime_proxy_info})()

                    def unassign(self, ep: str):
                        unassigned_by_email[tag].append(ep)
                        active_eps[tag] = [x for x in active_eps[tag] if x.endpoint != ep]

                    def get_consumption_user_info(self):
                        return type("_Info", (), {"paid_compute_units_balance": 50.0, "consumption_rate_hourly": 0.0, "assignments_count": len(active_eps[tag])})()

                return _Client()

            def _fake_build(creds, proxies=None):
                return _make_client(creds.refresh_token, 0.01 if creds.refresh_token == "r1" else 0.08)

            with (
                mock.patch("backend.colab_runtime.manager.require_sdk", return_value=fake_sdk),
                mock.patch("backend.colab_runtime.manager.sdk_availability", return_value={"available": True, "version": "0.7.5", "missing": [], "install_hint": ""}),
                mock.patch("backend.colab_runtime.manager.build_colab_client", side_effect=_fake_build),
                mock.patch("backend.colab_runtime.accounts.require_sdk", return_value=fake_sdk),
                mock.patch("backend.colab_runtime.accounts.build_colab_client", side_effect=_fake_build),
                mock.patch("backend.colab_runtime.manager.ensure_server_assets", return_value=assets),
                mock.patch("backend.colab_runtime.manager.wait_for_runtime_ready", return_value=True),
                mock.patch("backend.colab_runtime.manager.upload_and_start_server", return_value="https://win-tunnel.gradio.live"),
                mock.patch.object(mgr, "_start_keepalive"),
            ):
                mgr.start_wake(gpu="G4", race_accounts=True, persistent=False)
                mgr._wake_thread.join(timeout=4.0)

            self.assertEqual(unassigned_by_email["r1"], [])
            self.assertEqual(unassigned_by_email["r2"], ["ep-r2"])
            conn = mgr.active_connection_config()
            self.assertIsNotNone(conn)
            self.assertEqual(conn["account"], "a1@example.com")
            self.assertEqual(conn["url"], "https://win-tunnel.gradio.live")

            # Public status & node summary must NEVER contain the management password.
            pub_status = json.dumps(mgr.status(refresh_live=False))
            pub_summary = json.dumps(mgr.summary_for_node())
            self.assertNotIn(conn["password"], pub_status)
            self.assertNotIn(conn["password"], pub_summary)

    def test_recover_tunnel_preserves_zero_idle_timeout_and_stop_and_startup_recover(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr, cfg_box = self._make_manager(Path(tmp), {"default_gpu": "G4", "idle_timeout_minutes": 0, "persistent_wake": False, "race_accounts": False})
            assets = self._seed_assets(mgr.cache_dir)
            fake_sdk = _make_fake_sdk()
            a = _FakeAssignment(endpoint="ep-keep", accelerator=_FakeAccelerator.G4)
            stopped_eps: list[str] = []

            class _Client:
                def __init__(self, present=True):
                    self.present = present

                def list_assignments(self):
                    return [a] if self.present else []

                def unassign(self, ep: str):
                    stopped_eps.append(ep)
                    self.present = False

                def get_consumption_user_info(self):
                    return type("_Info", (), {"paid_compute_units_balance": 70.0, "consumption_rate_hourly": 12.0 if self.present else 0.0, "assignments_count": 1 if self.present else 0})()

            client = _Client(present=True)
            with (
                mock.patch("backend.colab_runtime.manager.require_sdk", return_value=fake_sdk),
                mock.patch("backend.colab_runtime.accounts.require_sdk", return_value=fake_sdk),
                mock.patch("backend.colab_runtime.manager.sdk_availability", return_value={"available": True, "version": "0.7.5", "missing": [], "install_hint": ""}),
                mock.patch("backend.colab_runtime.manager.build_colab_client", return_value=client),
                mock.patch("backend.colab_runtime.manager.wait_for_runtime_ready", return_value=True),
                mock.patch("backend.colab_runtime.manager.ensure_server_assets", return_value=assets),
                mock.patch("backend.colab_runtime.manager.recover_running_tunnel", return_value=("https://rec.gradio.live", "pw-" + "x" * 30, False)),
                mock.patch.object(mgr, "_start_keepalive") as mock_ka,
            ):
                rec_res = mgr.recover_tunnel()
                self.assertTrue(rec_res["ok"])
                self.assertFalse(rec_res["released"])
                saved = mgr._load_session_record()
                self.assertEqual(saved["idle_timeout_minutes"], 0)
                self.assertEqual(mgr.status(refresh_live=False)["config"]["idle_timeout_minutes"], 0)
                self.assertIsNone(mgr.status(refresh_live=False)["runtime"]["idle_remaining_seconds"])

                # Startup recover marks sleeping when remote assignment is missing.
                client.present = False
                mgr.startup_recover()
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and not mgr._load_session_record().get("sleeping"):
                    time.sleep(0.02)
                self.assertTrue(mgr._load_session_record().get("sleeping"))

                # Stop runtime releases active VMs and persists sleeping=True.
                client.present = True
                stop_res = mgr.stop_runtime(scope="all")
                self.assertEqual(stop_res["stopped_count"], 1)
                self.assertEqual(stopped_eps, ["ep-keep"])
                self.assertIsNone(mgr.active_connection_config())
                self.assertGreaterEqual(mock_ka.call_count, 1)


class ColabRoutesAndSettingsIntegrationTests(unittest.TestCase):
    def test_routes_dispatch_validation_and_easycolab_auto_sleep(self):
        calls: list[tuple] = []

        class _FakeManager:
            def status(self, refresh_live=False):
                calls.append(("status", refresh_live))
                return {"ok": True, "refresh_live": refresh_live}

            def start_wake(self, **kwargs):
                calls.append(("wake", kwargs))
                return {"ok": True, "wake": {"waking": True}}

            def stop_runtime(self, scope="current", account=""):
                calls.append(("stop", scope, account))
                return {"ok": True, "stopped_count": 1}

            def summary_for_node(self):
                return {"state": "connected", "gpu": "G4", "waking": False}

            def touch_activity(self):
                calls.append(("touch",))

        mgr = _FakeManager()
        router = create_router(mgr)

        class _FakeHandler:
            def __init__(self, path: str, body=None, auth_ok=True):
                self.path = path
                self._body = body
                self.auth_ok = auth_ok
                self.responses: list[tuple[int, dict]] = []

            def require_auth(self):
                return self.auth_ok

            def read_json_body(self, max_bytes=0):
                return self._body

            def send_json(self, payload, status=200):
                self.responses.append((status, payload))

        h_unauth = _FakeHandler("/api/colab/status", auth_ok=False)
        self.assertTrue(router.dispatch(h_unauth, "GET", "/api/colab/status"))
        self.assertEqual(h_unauth.responses, [])

        h_status = _FakeHandler("/api/colab/status?refresh=1")
        self.assertTrue(router.dispatch(h_status, "GET", "/api/colab/status"))
        self.assertEqual(h_status.responses, [(200, {"ok": True, "refresh_live": True})])

        h_bad = _FakeHandler("/api/colab/runtime/wake", body={"idle_timeout_minutes": "bad"})
        self.assertTrue(router.dispatch(h_bad, "POST", "/api/colab/runtime/wake"))
        self.assertEqual(h_bad.responses[0][0], 400)

        h_wake = _FakeHandler("/api/colab/runtime/wake", body={"gpu": "H100", "idle_timeout_minutes": 9999})
        self.assertTrue(router.dispatch(h_wake, "POST", "/api/colab/runtime/wake"))
        self.assertEqual(h_wake.responses[0][0], 202)
        self.assertEqual(calls[-1][1]["idle_timeout_minutes"], 720)

        # EasyColabH3Service calls colab_runtime.stop_runtime on auto_sleep when managed_colab is active.
        tasks = {
            "t1": {
                "id": "t1",
                "type": "easycolab-h3-video",
                "status": "queued",
                "params": {"model_id": "minimax_h3_10eros_max", "prompt": "hi", "auto_sleep": True},
            }
        }

        class _Client:
            def __init__(self):
                self.disconnected = 0

            def status(self, *_a, **_k):
                return {"gpu_name": "RTX PRO 6000", "loaded_model_ids": ["minimax_h3_10eros_max"]}

            def generate(self, _p):
                return {"job_id": "j1"}

            def job_status(self, _jid):
                return {"status": "completed", "filename": "a.mp4", "video_url": "/minimax_api/video/a.mp4"}

            def download_media(self, *_a, **_k):
                return b"mp4", "video/mp4", "https://t.gradio.live/minimax_api/video/a.mp4"

            def disconnect(self):
                self.disconnected += 1

        def _fake_update_fields(tid, **kw):
            parsed = dict(kw)
            if isinstance(parsed.get("params"), str):
                parsed["params"] = json.loads(parsed["params"])
            tasks[tid].update(parsed)

        fake_client = _Client()
        with tempfile.TemporaryDirectory() as tmp:
            svc = EasyColabH3Service(
                get_config=lambda: {
                    "effective_base_url": "https://t.gradio.live",
                    "effective_password": "pw",
                    "connection_source": "managed_colab",
                    "auto_load_model": True,
                    "task_timeout_seconds": 60,
                },
                create_task=lambda *_a, **_k: None,
                get_task=lambda tid: tasks.get(tid),
                get_all_tasks=lambda: list(tasks.values()),
                update_task=lambda tid, status, **kw: tasks[tid].update({"status": status, **kw}),
                update_task_status=lambda *_a, **_k: None,
                update_task_fields=_fake_update_fields,
                daily_output_dir=lambda: Path(tmp),
                send_document=lambda *_a, **_k: True,
                colab_runtime=mgr,
            )
            with mock.patch.object(svc, "_client", return_value=fake_client):
                cat = svc.catalog()
                self.assertEqual(cat["connection_source"], "managed_colab")
                self.assertEqual(cat["colab"]["gpu"], "G4")
                svc.run("t1", body={"model_id": "minimax_h3_10eros_max", "prompt": "hi"})

        self.assertEqual(tasks["t1"]["status"], "succeeded_no_telegram")
        self.assertEqual(fake_client.disconnected, 0)
        self.assertIn(("stop", "current", ""), calls)
        self.assertIn(("touch",), calls)

    def test_system_settings_sanitizes_and_preserves_zero_colab_idle_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.json"
            settings_path.write_text("{}", encoding="utf-8")
            with mock.patch.dict("os.environ", {"APP_SETTINGS_PATH": str(settings_path)}, clear=False):
                updated = _sanitize_system_settings_patch(
                    {
                        "colab": {
                            "default_gpu": "h100",
                            "idle_timeout_minutes": 0,
                            "persistent_wake": False,
                            "race_accounts": True,
                            "server_bundle_dir": "  /tmp/server  ",
                        }
                    }
                )
                self.assertEqual(updated["colab"]["default_gpu"], "H100")
                self.assertEqual(updated["colab"]["idle_timeout_minutes"], 0)
                self.assertFalse(updated["colab"]["persistent_wake"])
                self.assertTrue(updated["colab"]["race_accounts"])

                settings_path.write_text(json.dumps(updated), encoding="utf-8")
                clamped = _sanitize_system_settings_patch({"colab": {"idle_timeout_minutes": 9999, "default_gpu": "INVALID"}})
                self.assertEqual(clamped["colab"]["idle_timeout_minutes"], 720)
                self.assertEqual(clamped["colab"]["default_gpu"], "H100")

        common_args = dict(
            PORT=18463,
            SERVER_HOST="127.0.0.1",
            TELEGRAM_AUTH_ALLOWED_IDS=[],
            archive_scan_roots=lambda: [],
            get_comfy_config=lambda: {},
            get_cyimg_config=lambda: {},
            get_database_path=lambda: Path("db.sqlite3"),
            get_colab_runtime_config=lambda: {"default_gpu": "G4", "idle_timeout_minutes": 0, "persistent_wake": True, "race_accounts": False, "server_bundle_dir": ""},
            get_easycolab_config=lambda: {"connection_source": "managed_colab", "managed_connected": True, "managed_account": "u@example.com", "managed_gpu": "G4", "password": "super-secret-colab-pw"},
            get_miniapp_access_password=lambda: "",
            get_nano_banana_api_base_url=lambda: "",
            get_nano_banana_api_key=lambda: "",
            get_prompt_skill_config=lambda: {},
            get_server_config=lambda: {},
            get_storage_config=lambda: {"data_root": "data", "image_archive_dir": "out", "source_image_dir": "src"},
            get_telegram_config=lambda: {},
            get_third_party_image_config=lambda: {},
            get_yunwu_api_base_url=lambda: "",
            get_yunwu_api_key=lambda: "",
            source_image_roots=lambda: [],
        )
        diag = _collect_system_diagnostics(
            **common_args,
            TELEGRAM_AUTH_BOT_TOKEN="",
            _auth_enabled=lambda: False,
            _collect_chatgpt_pool_status=lambda: {},
            _collect_comfy_workflows=lambda: {"items": []},
            _path_diagnostics=lambda *_a, **_k: {},
            get_gpt_provider_auth_status=lambda: {},
            get_managed_codex_oauth_status=lambda: {},
        )
        self.assertEqual(diag["colab"]["idle_timeout_minutes"], 0)
        self.assertTrue(diag["easycolab"]["managed_connected"])
        self.assertNotIn("super-secret-colab-pw", json.dumps(diag))
        self.assertNotIn("password", diag["easycolab"])

        settings_view = _collect_system_settings(
            **common_args,
            ensure_pinterest_auth_storage=lambda: {},
            get_chatgpt_pool_public_config=lambda: {},
            get_gpt_provider_config=lambda: {},
            get_managed_codex_oauth_public_config=lambda: {},
            get_pinterest_browser_login_capability=lambda: {},
            get_pinterest_config=lambda: {},
            get_proxy_config=lambda *a: {},
        )
        self.assertEqual(settings_view["settings"]["colab"]["idle_timeout_minutes"], 0)
        self.assertTrue(settings_view["settings"]["easycolab"]["managed_connected"])
        self.assertNotIn("super-secret-colab-pw", json.dumps(settings_view))
        self.assertNotIn("password", settings_view["settings"]["easycolab"])

    def test_launcher_comfyui_clone_guard_merges_existing_custom_nodes(self):
        import ast
        import shutil as real_shutil
        import subprocess as real_subprocess

        tree = ast.parse(deployer._CANVASHUB_LAUNCHER_PY)
        fn_node = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "_install_comfyui_clone_guard"
        )
        ns = {
            "os": os,
            "shutil": real_shutil,
            "subprocess": type("_FakeSubprocess", (), {"CompletedProcess": real_subprocess.CompletedProcess}),
        }
        exec(compile(ast.Module(body=[fn_node], type_ignores=[]), "<launcher>", "exec"), ns)

        with tempfile.TemporaryDirectory() as tmp:
            comfy_dir = Path(tmp) / "ComfyUI"
            existing_ext = comfy_dir / "custom_nodes" / "ComfyUI-H3-Corrector" / "__init__.py"
            existing_ext.parent.mkdir(parents=True, exist_ok=True)
            existing_ext.write_text("# preinstalled", encoding="utf-8")

            recorded_cmds = []

            def fake_run(cmd, *args, **kwargs):
                recorded_cmds.append(list(cmd))
                if cmd[:2] == ["git", "clone"]:
                    dest = Path(cmd[-1])
                    dest.mkdir(parents=True, exist_ok=True)
                    (dest / "main.py").write_text("# comfy main", encoding="utf-8")
                    (dest / "custom_nodes").mkdir(exist_ok=True)
                    (dest / "custom_nodes" / "__init__.py").write_text("# repo init", encoding="utf-8")
                return real_subprocess.CompletedProcess(cmd, 0)

            ns["subprocess"].run = fake_run
            ns["_install_comfyui_clone_guard"]()

            res = ns["subprocess"].run(
                ["git", "clone", "--depth", "1", "https://github.com/comfyanonymous/ComfyUI.git", str(comfy_dir)],
                check=True,
            )
            self.assertEqual(res.returncode, 0)
            self.assertEqual(len(recorded_cmds), 1)
            self.assertEqual(recorded_cmds[0][-1], f"{comfy_dir}.canvashub_tmp")
            self.assertTrue((comfy_dir / "main.py").is_file())
            self.assertTrue(existing_ext.is_file())
            self.assertTrue((comfy_dir / "custom_nodes" / "__init__.py").is_file())
            self.assertFalse(Path(f"{comfy_dir}.canvashub_tmp").exists())

            # Unrelated commands pass through unmodified.
            ns["subprocess"].run(["echo", "ok"], check=False)
            self.assertEqual(recorded_cmds[-1], ["echo", "ok"])

    def test_comfy_h3_image_addon_registration_prompt_load_inference_and_abort(self):
        import ast
        import base64
        import io
        import threading
        import types
        from PIL import Image
        from backend.colab_runtime import h3_image_comfy_addon as addon

        # Launcher AST, torch protection, no diffusers preinstall, and addon staging.
        self.assertNotIn("diffusers>=0.43.0", deployer._ENSURE_ENV_SCRIPT)
        self.assertIn('not in {"torch", "torchvision", "torchaudio"}', deployer._ENSURE_ENV_SCRIPT)
        ast.parse(deployer._CANVASHUB_LAUNCHER_PY)
        self.assertIn("_canvashub_h3_image_addon.py", deployer._REMOTE_LAUNCH_AND_POLL)
        self.assertIn("_install_comfy_h3_image_from_stack", deployer._CANVASHUB_LAUNCHER_PY)

        staged_contents = mock.Mock()
        staged_script = deployer._stage_password_and_build_code(
            staged_contents,
            "a" * 32,
            20,
            deployer._REMOTE_LAUNCH_AND_POLL,
        )
        self.assertIn("H3_IMAGE_ADDON_SRC =", staged_script)
        self.assertIn("install_comfy_h3_image_addon", staged_script)

        # Prompt construction for T2I (8MP VAEDecode), I2I (3 refs), and 16MP (VAEDecodeTiled).
        g_t2i = addon.build_comfy_h3_image_prompt(prompt="sunset cityscape", width=2176, height=3840, seed=42)
        self.assertEqual(g_t2i["1"]["inputs"]["unet_name"], addon.H3_IMAGE_UNET)
        self.assertEqual(g_t2i["2"]["inputs"]["clip_name"], addon.H3_IMAGE_CLIP)
        self.assertEqual(g_t2i["2"]["inputs"]["type"], "minimax")
        self.assertEqual(g_t2i["3"]["inputs"]["vae_name"], addon.H3_IMAGE_VAE)
        self.assertEqual(g_t2i["5"]["class_type"], "MiniMaxH3ImageConditioning")
        self.assertEqual(g_t2i["8"]["class_type"], "VAEDecode")
        self.assertNotIn("images.image_0", g_t2i["5"]["inputs"])

        g_i2i = addon.build_comfy_h3_image_prompt(
            prompt="edit character",
            width=3072,
            height=5472,
            seed=99,
            ref_image_filenames=["a.png", "b.png", "c.png"],
            tiled_vae_schema={"samples": [], "vae": [], "tile_size": [], "overlap": [], "temporal_size": []},
        )
        self.assertEqual(g_i2i["40"]["inputs"]["image"], "a.png")
        self.assertEqual(g_i2i["41"]["inputs"]["image"], "b.png")
        self.assertEqual(g_i2i["42"]["inputs"]["image"], "c.png")
        self.assertEqual(g_i2i["5"]["inputs"]["images.image_0"], ["40", 0])
        self.assertEqual(g_i2i["5"]["inputs"]["images.image_1"], ["41", 0])
        self.assertEqual(g_i2i["5"]["inputs"]["images.image_2"], ["42", 0])
        self.assertEqual(g_i2i["8"]["class_type"], "VAEDecodeTiled")
        self.assertEqual(g_i2i["8"]["inputs"]["tile_size"], 1024)
        self.assertEqual(g_i2i["8"]["inputs"]["temporal_size"], 64)

        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = Path(tmp) / "ComfyUI"
            (comfy_root / "input").mkdir(parents=True)
            (comfy_root / "output" / "image").mkdir(parents=True)
            out_file = comfy_root / "output" / "image" / "out_00001_.png"
            Image.new("RGB", (64, 64), (12, 34, 56)).save(out_file)
            # Ensure output size > 256 bytes.
            large_img = Image.new("RGB", (512, 512))
            large_img.putdata([(i % 255, (i * 3) % 255, (i * 7) % 255) for i in range(512 * 512)])
            large_img.save(out_file)

            def b64_png(rgb):
                buf = io.BytesIO()
                Image.new("RGB", (16, 16), rgb).save(buf, format="PNG")
                return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

            def decode_b64(s):
                raw = s.split(",", 1)[1] if "," in s else s
                return Image.open(io.BytesIO(base64.b64decode(raw)))

            comfy_requests = []
            cancel_ev = threading.Event()
            abort_ev = threading.Event()
            hist_polls = [0]

            def fake_json_req(url, payload=None, timeout=10.0):
                comfy_requests.append((url, payload))
                if "/object_info/MiniMaxH3ImageConditioning" in url:
                    return {"MiniMaxH3ImageConditioning": {"input": {"required": {"prompt": ["STRING"]}}}}
                if "/object_info/UNETLoader" in url:
                    return {"UNETLoader": {"input": {"required": {}}}}
                if "/object_info/VAEDecodeTiled" in url:
                    return {"VAEDecodeTiled": {"input": {"required": {"samples": [], "vae": [], "tile_size": [], "overlap": []}}}}
                if url.endswith("/prompt"):
                    return {"prompt_id": "pid-h3-1"}
                if "/history/pid-h3-1" in url:
                    hist_polls[0] += 1
                    if hist_polls[0] == 1:
                        return {}
                    return {
                        "pid-h3-1": {
                            "status": {"completed": True, "status_str": "success"},
                            "outputs": {
                                "9": {"images": [{"filename": "out_00001_.png", "subfolder": "image", "type": "output"}]}
                            },
                        }
                    }
                if url.endswith("/interrupt"):
                    return {"ok": True}
                return {}

            async_calls = []

            def fake_orig_run_async(job_id, req):
                async_calls.append((job_id, req))
                pipe_info, mode_label = app_globals["load_minimax_h3_image_pipeline"](
                    "minimax_h3_image", app_globals["MODEL_CATALOG"]["minimax_h3_image"], 95.0, 94.0
                )
                self.assertEqual(pipe_info["backend"], "comfy_h3")
                self.assertIn("Pruned BF16", mode_label)
                return app_globals["run_minimax_h3_image_inference"](
                    pipe_info,
                    "three refs prompt",
                    2176,
                    3840,
                    123,
                    ref_images=[Image.new("RGB", (8, 8))],
                )

            class AbortErr(Exception):
                pass

            start_calls = []
            app_globals = {
                "COMFY_BACKEND": 28188,
                "COMFYUI_STATE": {"progress": 0.5, "status_message": "启动中"},
                "MODEL_DOWNLOAD_STATE": {"progress": 0.0, "message": ""},
                "COMFY_PRESET_WORKFLOW_PACKS": [{"id": "minimax_h3_10eros_max", "models": [], "workflows": []}],
                "MODEL_CATALOG": {
                    "minimax_h3_image": {"id": "minimax_h3_image", "name": "Old 126GB", "files": [("old", "old")]},
                },
                "MINIMAX_H3_IMAGE_FILES": [("old", "old")],
                "BUILTIN_MODEL_IDS": {"minimax_h3_10eros_max"},
                "_CACHED_FILE_STATUS_MAP": {"minimax_h3_image": (1.0, {})},
                "start_comfyui_core": lambda unload_existing=False, force_restart=False: (
                    start_calls.append((unload_existing, force_restart)) or (True, "ok")
                ),
                "_comfy_api_json_request": fake_json_req,
                "_resolve_comfyui_persistence_paths": lambda: (str(comfy_root), str(comfy_root), "local_only", "SSD", False),
                "decode_base64_image": decode_b64,
                "JOBS": {"job-1": {"status": "running", "progress": 0.0, "message": "", "elapsed": 0.0}},
                "_JOB_CANCEL_EVENTS": {"job-1": cancel_ev},
                "ABORT_GENERATION_EVENT": abort_ev,
                "GenerationAbortedError": AbortErr,
                "touch_activity": lambda: None,
                "get_comfyui_live_task_snapshot": lambda: {
                    "active": True,
                    "prompt_id": "pid-h3-1",
                    "progress": 0.65,
                    "summary_line": "采样 4/6",
                },
                "_run_async_generation_job": fake_orig_run_async,
                "load_minimax_h3_image_pipeline": lambda *a, **kw: self.fail("old loader called"),
                "run_minimax_h3_image_inference": lambda *a, **kw: self.fail("old runner called"),
            }

            self.assertTrue(addon.install_comfy_h3_image_addon(app_globals))
            # Strictly idempotent on repeated calls.
            self.assertFalse(addon.install_comfy_h3_image_addon(app_globals))

            spec = app_globals["MODEL_CATALOG"]["minimax_h3_image"]
            self.assertEqual(spec["comfy_pack_id"], "minimax_h3_image")
            self.assertEqual(spec["approx_size_gb"], 53.47)
            self.assertEqual(
                [fn for fn, _ in spec["files"]],
                [
                    "diffusion_models/minimax_h3_image_pruned_bf16.safetensors",
                    "text_encoders/qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors",
                    "vae/minimax_h3_image_vae_fp16.safetensors",
                    "loras/kook_minimax_h3_image_chenxing.safetensors",
                ],
            )
            pack = next(p for p in app_globals["COMFY_PRESET_WORKFLOW_PACKS"] if p["id"] == "minimax_h3_image")
            self.assertEqual(pack["workflows"], [])
            self.assertEqual(pack["custom_nodes"], [])
            self.assertEqual(len(pack["models"]), 4)
            self.assertIn("minimax_h3_image", app_globals["BUILTIN_MODEL_IDS"])

            req_obj = types.SimpleNamespace(
                task_mode="i2i_edit",
                ref_images_base64=[b64_png((200, 0, 0)), b64_png((0, 200, 0)), b64_png((0, 0, 200))],
            )
            with (
                mock.patch("backend.colab_runtime.h3_image_comfy_addon._is_local_comfy_ready", return_value=False),
                mock.patch("backend.colab_runtime.h3_image_comfy_addon.time.sleep", return_value=None),
            ):
                img_out = app_globals["_run_async_generation_job"]("job-1", req_obj)

            self.assertEqual(img_out.size, (512, 512))
            self.assertEqual(start_calls, [(False, False)])
            self.assertEqual(app_globals["JOBS"]["job-1"]["message"], "采样 4/6")
            self.assertEqual(app_globals["JOBS"]["job-1"]["progress"], 0.65)
            # Temp ref images uploaded into ComfyUI/input/ were cleaned up after completion.
            self.assertEqual(list((comfy_root / "input").glob("canvashub_h3img_*")), [])
            # Verify submitted ComfyUI prompt received all 3 reference images.
            prompt_sub = next(p["prompt"] for u, p in comfy_requests if u.endswith("/prompt"))
            self.assertEqual(len([k for k in prompt_sub["5"]["inputs"] if k.startswith("images.image_")]), 3)

            # Abort path triggers ComfyUI /interrupt and raises GenerationAbortedError.
            abort_ev.set()
            comfy_requests.clear()
            with mock.patch("backend.colab_runtime.h3_image_comfy_addon.time.sleep", return_value=None):
                with self.assertRaises(AbortErr):
                    app_globals["run_minimax_h3_image_inference"](
                        {"port": 28188}, "abort test", 2176, 3840, 7
                    )
            self.assertTrue(any(u.endswith("/interrupt") for u, _ in comfy_requests))

    def test_comfy_addon_bypasses_public_cloudflare_tunnel_and_adopts_local_backend(self):
        from backend.colab_runtime import h3_image_comfy_addon as addon

        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "comfy_state.json"
            comfy_root = Path(tmp) / "ComfyUI"
            comfy_root.mkdir()

            local_ready = [False]
            cf_orig_calls = [0]
            ws_started = [0]
            unload_calls = []
            wired_calls = []
            beginner_calls = []
            sync_started = [0]
            orig_start_calls = [0]

            class _DummyProc:
                def __init__(self):
                    self.terminated = False

                def terminate(self):
                    self.terminated = True

                def wait(self, timeout=None):
                    return 0

            dummy_tunnel = _DummyProc()

            def orig_ensure_cloudflared():
                cf_orig_calls[0] += 1
                return "/usr/local/bin/cloudflared"

            def fake_orig_start(unload_existing=False, force_restart=False):
                orig_start_calls[0] += 1
                try:
                    # Simulate local ComfyUI /system_stats becoming ready before Step 6 cloudflared.
                    local_ready[0] = True
                    app_globals["_ensure_cloudflared_binary"]()
                    return True, "unexpected cloudflared success"
                except Exception as exc:
                    err_msg = f"ComfyUI 启动出错: {exc}"
                    app_globals["COMFYUI_STATE"]["status_message"] = err_msg
                    app_globals["COMFYUI_STATE"]["progress"] = 0.0
                    return False, err_msg

            def fake_orig_adopt():
                app_globals["_ensure_cloudflared_binary"]()

            app_globals = {
                "COMFY_BACKEND": 28188,
                "COMFYUI_STATE": {
                    "is_running": False,
                    "is_starting": False,
                    "public_url": "",
                    "progress": 0.0,
                    "status_message": "",
                    "tunnel_proc": dummy_tunnel,
                    "local_port": 28188,
                },
                "COMFY_PRESET_WORKFLOW_PACKS": [],
                "MODEL_CATALOG": {},
                "_COMFY_STATE_FILE": str(state_file),
                "_COMFY_STATUS_CACHE": {"ts": 999.0},
                "_COMFY_BG_SYNC_STARTED": False,
                "_COMFY_ADOPT_CHECKED": False,
                "_comfyui_periodic_drive_sync_loop": lambda: sync_started.__setitem__(0, sync_started[0] + 1),
                "_ensure_comfyui_ws_progress_monitor": lambda: ws_started.__setitem__(0, ws_started[0] + 1),
                "_scan_comfyui_counts_and_outputs": lambda: ((4, 7, 0), []),
                "_resolve_comfyui_persistence_paths": lambda: (str(comfy_root), str(comfy_root), "local_only", "SSD", False),
                "_get_comfy_nvme_models_root": lambda _mode="": None,
                "_wire_comfyui_hybrid_models_dir": lambda c, p, n, extra_subdirs=None: wired_calls.append(tuple(extra_subdirs or ())),
                "_ensure_comfyui_beginner_assets": lambda c, p: beginner_calls.append((c, p)),
                "unload_model_from_vram_core": lambda target: unload_calls.append(target),
                "touch_activity": lambda: None,
                "_ensure_cloudflared_binary": orig_ensure_cloudflared,
                "_try_adopt_running_comfyui": fake_orig_adopt,
                "start_comfyui_core": fake_orig_start,
            }

            self.assertTrue(addon.install_comfy_h3_image_addon(app_globals))

            with mock.patch(
                "backend.colab_runtime.h3_image_comfy_addon._is_local_comfy_ready",
                side_effect=lambda _port, timeout=2.0: local_ready[0],
            ):
                # 1) Cold start succeeds locally without calling orig _ensure_cloudflared_binary.
                ok, msg = app_globals["start_comfyui_core"](unload_existing=False, force_restart=False)
                self.assertTrue(ok)
                self.assertIn("127.0.0.1:28188", msg)
                self.assertEqual(orig_start_calls[0], 1)
                self.assertEqual(cf_orig_calls[0], 0)
                self.assertTrue(dummy_tunnel.terminated)
                self.assertIsNone(app_globals["COMFYUI_STATE"]["tunnel_proc"])
                self.assertTrue(app_globals["COMFYUI_STATE"]["is_running"])
                self.assertEqual(app_globals["COMFYUI_STATE"]["public_url"], "http://127.0.0.1:28188")
                self.assertEqual(app_globals["COMFYUI_STATE"]["progress"], 1.0)
                self.assertEqual(ws_started[0], 1)
                self.assertEqual(app_globals["_COMFY_STATUS_CACHE"]["ts"], 0.0)
                self.assertIs(app_globals["_ensure_cloudflared_binary"], orig_ensure_cloudflared)
                self.assertEqual(
                    json.loads(state_file.read_text(encoding="utf-8")),
                    {"public_url": "http://127.0.0.1:28188", "port": 28188},
                )

                # 2) Fast adopt skips orig_start when local ComfyUI is already ready.
                app_globals["COMFYUI_STATE"]["is_running"] = False
                ok2, msg2 = app_globals["start_comfyui_core"](unload_existing=True, force_restart=False)
                self.assertTrue(ok2)
                self.assertIn("接管", msg2)
                self.assertEqual(orig_start_calls[0], 1)
                self.assertEqual(unload_calls, ["all"])
                self.assertEqual(wired_calls, [("diffusion_models", "text_encoders", "vae", "h3_correctors")])
                self.assertEqual(beginner_calls, [(str(comfy_root), str(comfy_root))])

                # 3) _try_adopt_running_comfyui adopts without invoking cloudflared.
                app_globals["COMFYUI_STATE"]["is_running"] = False
                app_globals["_COMFY_ADOPT_CHECKED"] = False
                app_globals["_try_adopt_running_comfyui"]()
                self.assertTrue(app_globals["COMFYUI_STATE"]["is_running"])
                self.assertEqual(cf_orig_calls[0], 0)

                # 4) Stale COMFYUI_STATE(is_running=True) with dead local port resets state & forces relaunch.
                local_ready[0] = False
                app_globals["COMFYUI_STATE"]["is_running"] = True
                app_globals["COMFYUI_STATE"]["public_url"] = "http://127.0.0.1:28188"
                seen_stale_call = []

                def _orig_relaunch(unload_existing=False, force_restart=False):
                    seen_stale_call.append(
                        (app_globals["COMFYUI_STATE"].get("is_running"), app_globals["COMFYUI_STATE"].get("public_url"), force_restart)
                    )
                    local_ready[0] = True
                    return False, "Cloudflare tunnel skipped"

                app_globals["start_comfyui_core"] = _orig_relaunch
                # Wrap again against clean target to isolate _wrapped_start_comfyui_core behavior.
                relaunch_globals = dict(app_globals, _try_adopt_running_comfyui=lambda: None)
                relaunch_globals.pop("_CANVASHUB_COMFY_H3_IMAGE_INSTALLED", None)
                addon.install_comfy_h3_image_addon(relaunch_globals)
                ok_relaunch, msg_relaunch = relaunch_globals["start_comfyui_core"](unload_existing=False, force_restart=False)
                self.assertTrue(ok_relaunch)
                self.assertIn("127.0.0.1:28188", msg_relaunch)
                self.assertEqual(seen_stale_call, [(False, "", True)])

                # 5) Genuine ComfyUI startup failure propagates False cleanly.
                local_ready[0] = False
                app_globals["COMFYUI_STATE"]["is_running"] = False
                app_globals["COMFYUI_STATE"]["public_url"] = ""
                orig_fail = lambda unload_existing=False, force_restart=False: (False, "ComfyUI 启动出错: git clone failed")
                app_globals["start_comfyui_core"] = orig_fail
                app_globals.pop("_CANVASHUB_COMFY_H3_IMAGE_INSTALLED", None)
                self.assertTrue(addon.install_comfy_h3_image_addon(app_globals))
                ok3, err3 = app_globals["start_comfyui_core"](unload_existing=False, force_restart=True)
                self.assertFalse(ok3)
                self.assertIn("git clone failed", err3)
                self.assertFalse(app_globals["COMFYUI_STATE"]["is_running"])

    def test_probe_script_detects_outdated_addon_and_triggers_hot_restart(self):
        compile(deployer._PROBE_SCRIPT, "<probe>", "exec")
        expected_sha = deployer._current_h3_addon_sha16()
        self.assertRegex(expected_sha, r"^[0-9a-f]{16}$")

        sess = _FakeSessionState()
        pw = deployer.generate_management_password()
        executed: list[str] = []
        logs: list[str] = []

        class _FakeContents:
            def upload(self, local_path: str, remote_path: str):
                del local_path, remote_path

        def _fake_exec(_sess, code: str, **_kwargs):
            executed.append(code)
            if "PROBE_MISS:" in code:
                return [{"text": "PROBE_MISS:app_alive=1 has_url=1 addon_ok=0\n"}]
            return [{"text": "WAKE_URL:https://restarted-addon.gradio.live\n"}]

        with tempfile.TemporaryDirectory() as tmp:
            app_p = Path(tmp) / "app.py"
            auth_p = Path(tmp) / "runtime_auth.py"
            app_p.write_text("# app", encoding="utf-8")
            auth_p.write_text("# auth", encoding="utf-8")

            with (
                mock.patch("backend.colab_runtime.deployer.build_contents_client", return_value=_FakeContents()),
                mock.patch("backend.colab_runtime.deployer._execute_on_runtime", side_effect=_fake_exec),
            ):
                url, active_pw, reused = deployer.recover_running_tunnel(
                    sess,
                    app_p,
                    auth_p,
                    stored_password=pw,
                    new_password="new-" + pw[:24],
                    on_log=logs.append,
                )

        self.assertFalse(reused)
        self.assertEqual(url, "https://restarted-addon.gradio.live")
        self.assertEqual(active_pw, "new-" + pw[:24])
        self.assertEqual(len(executed), 2)
        self.assertIn(f"EXPECTED_ADDON_SHA = '{expected_sha}'", executed[0])
        self.assertIn("KILL_LLAMA = False", executed[1])
        self.assertIn("H3_IMAGE_ADDON_SRC =", executed[1])
        self.assertTrue(any("检测到云端推理扩展已更新" in msg for msg in logs))

    def test_patch_comfy_h3_video_prompt_and_corrector_install_guard(self):
        from backend.colab_runtime import h3_image_comfy_addon as addon

        # 1) Normal t2va Sulphur-3 graph with VAELoader "4": rewrites MiniMaxH3TextToVideo -> MiniMaxH3ImageToVideo + vae.
        t2va_graph = {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "s3.safetensors"}},
            "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl.safetensors", "type": "minimax"}},
            "4": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_video_vae_int8_convrot.safetensors"}},
            "5": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_audio_vae_fp32.safetensors"}},
            "8": {
                "class_type": "MiniMaxH3TextToVideo",
                "inputs": {"clip": ["3", 0], "prompt": "cinema", "width": 704, "height": 1280, "length": 124},
            },
            "12": {"class_type": "CFGGuider", "inputs": {"positive": ["8", 0], "cfg": 1.0}},
            "13": {"class_type": "SamplerCustomAdvanced", "inputs": {"latent_image": ["8", 1]}},
            "17": {"class_type": "LoadH3Corrector", "inputs": {"corrector": "s3_corrector.safetensors"}},
            "18": {"class_type": "ApplyH3Corrector", "inputs": {"model": ["2", 0], "corrector": ["17", 0]}},
        }
        fixed, was_patched = addon.patch_comfy_h3_video_prompt(t2va_graph)
        self.assertTrue(was_patched)
        self.assertEqual(fixed["8"]["class_type"], "MiniMaxH3ImageToVideo")
        self.assertEqual(fixed["8"]["inputs"]["vae"], ["4", 0])
        self.assertEqual(fixed["12"]["inputs"]["positive"], ["8", 0])
        self.assertEqual(fixed["13"]["inputs"]["latent_image"], ["8", 1])

        # 2) Fallback when VAELoader is absent: splits into CLIPTextEncode + EmptyMiniMaxH3LatentAV and rewires.
        no_vae_graph = {
            "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen.safetensors"}},
            "8": {
                "class_type": "MiniMaxH3TextToVideo",
                "inputs": {"clip": ["3", 0], "prompt": "fallback test", "width": 1056, "height": 608, "length": 124},
            },
            "12": {"class_type": "BasicGuider", "inputs": {"conditioning": ["8", 0]}},
            "13": {"class_type": "SamplerCustomAdvanced", "inputs": {"latent_image": ["8", 1]}},
        }
        split_graph, was_split = addon.patch_comfy_h3_video_prompt(no_vae_graph)
        self.assertTrue(was_split)
        self.assertEqual(split_graph["6"]["class_type"], "CLIPTextEncode")
        self.assertEqual(split_graph["6"]["inputs"], {"clip": ["3", 0], "text": "fallback test"})
        self.assertEqual(split_graph["8"]["class_type"], "EmptyMiniMaxH3LatentAV")
        self.assertEqual(split_graph["8"]["inputs"], {"width": 1056, "height": 608, "length": 124})
        self.assertEqual(split_graph["12"]["inputs"]["conditioning"], ["6", 0])
        self.assertEqual(split_graph["13"]["inputs"]["latent_image"], ["8", 0])

        # 3) Wrapped _build_comfy_h3_api_prompt_for_request installs missing ComfyUI-H3-Corrector and restarts ComfyUI.
        with tempfile.TemporaryDirectory() as tmp:
            has_corrector = [False]
            install_calls = []
            restart_calls = []
            wired_calls = []

            def fake_json_req(url, payload=None, timeout=5.0):
                if "/object_info/LoadH3Corrector" in url:
                    return {"LoadH3Corrector": {"input": {"required": {}}}} if has_corrector[0] else {}
                return {}

            def fake_start_comfy(unload_existing=False, force_restart=False):
                restart_calls.append((unload_existing, force_restart))
                has_corrector[0] = True
                return True, "ok"

            app_globals = {
                "COMFY_BACKEND": 28188,
                "COMFYUI_STATE": {"local_port": 28188, "is_running": True},
                "MODEL_CATALOG": {},
                "COMFY_PRESET_WORKFLOW_PACKS": [
                    {
                        "id": "minimax_h3_sulphur3",
                        "models": [],
                        "workflows": [],
                        "custom_nodes": [{"type": "zip", "name": "ComfyUI-H3-Corrector", "url": "https://example.invalid/s3.zip"}],
                    }
                ],
                "_comfy_api_json_request": fake_json_req,
                "start_comfyui_core": fake_start_comfy,
                "_install_comfy_pack_custom_nodes": lambda c, p, spec: install_calls.append((c, p, spec)) or True,
                "_resolve_comfyui_persistence_paths": lambda: (tmp, tmp, "local_only", "SSD", False),
                "_get_comfy_nvme_models_root": lambda _mode="": None,
                "_wire_comfyui_hybrid_models_dir": lambda c, p, n, extra_subdirs=None: wired_calls.append(tuple(extra_subdirs or ())),
                "_build_comfy_h3_api_prompt_for_request": lambda *a, **kw: dict(t2va_graph),
            }
            self.assertTrue(addon.install_comfy_h3_image_addon(app_globals))
            out_graph = app_globals["_build_comfy_h3_api_prompt_for_request"]("comfy_h3_sulphur3")
            self.assertEqual(out_graph["8"]["class_type"], "MiniMaxH3ImageToVideo")
            self.assertEqual(len(install_calls), 1)
            self.assertEqual(restart_calls, [(False, True)])
            self.assertIn("h3_correctors", wired_calls[0])

    def test_manager_append_runtime_log_deduplicates_and_exposes_logs_in_summary(self):
        from backend.colab_runtime.manager import ColabRuntimeManager

        with tempfile.TemporaryDirectory() as tmp:
            mgr = ColabRuntimeManager(Path(tmp), get_config=lambda: {})
            self.assertTrue(mgr.append_runtime_log("[模型下载] 36% · 正在下载 s3.safetensors"))
            # Same message consecutive duplicate is suppressed.
            self.assertFalse(mgr.append_runtime_log("[模型下载] 36% · 正在下载 s3.safetensors"))
            self.assertTrue(mgr.append_runtime_log("[模型下载] 72% · 正在下载 s3.safetensors"))
            summary = mgr.summary_for_node()
            self.assertEqual(len(summary["logs"]), 2)
            self.assertIn("[模型下载] 36% · 正在下载 s3.safetensors", summary["logs"][0])
            self.assertIn("[模型下载] 72% · 正在下载 s3.safetensors", summary["logs"][1])
            # Runtime log append does NOT overwrite wake banner message when not waking.
            self.assertEqual(summary["wake_message"], "")

            # In-place update when consecutive replace_key matches; new line when key changes or clears.
            self.assertTrue(mgr.append_runtime_log("[模型下载] 40% · 文件A (100 MB/s)", replace_key="download:m:[1/4]"))
            count_at_key = len(mgr.summary_for_node()["logs"])
            self.assertFalse(mgr.append_runtime_log("[模型下载] 40% · 文件A (100 MB/s)", replace_key="download:m:[1/4]"))
            self.assertTrue(mgr.append_runtime_log("[模型下载] 55% · 文件A (180 MB/s)", replace_key="download:m:[1/4]"))
            logs_after_replace = mgr.summary_for_node()["logs"]
            self.assertEqual(len(logs_after_replace), count_at_key)
            self.assertIn("55% · 文件A (180 MB/s)", logs_after_replace[-1])
            self.assertTrue(mgr.append_runtime_log("[模型下载] 已完成", replace_key=""))
            self.assertEqual(len(mgr.summary_for_node()["logs"]), count_at_key + 1)

    def test_install_addon_registers_triprism_and_patches_prompt(self):
        from types import SimpleNamespace
        from backend.colab_runtime import h3_image_comfy_addon as addon

        tri_t2va_graph = {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "10Eros_Max_8stepTurbo_v1.0_hybrid-int8_HQ.safetensors"}},
            "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors", "type": "minimax"}},
            "4": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_video_vae_int8_convrot.safetensors"}},
            "5": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_audio_vae_fp32.safetensors"}},
            "8": {"class_type": "MiniMaxH3TextToVideo", "inputs": {"clip": ["3", 0], "prompt": "triprism test", "width": 1056, "height": 608, "length": 124}},
            "10": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "lcm"}},
            "12": {"class_type": "BasicGuider", "inputs": {"conditioning": ["8", 0]}},
        }
        app_globals = {
            "MODEL_CATALOG": {},
            "COMFY_PRESET_WORKFLOW_PACKS": [],
            "BUILTIN_MODEL_IDS": set(),
            "_CACHED_FILE_STATUS_MAP": {"minimax_h3_triprism": (1.0, {})},
            "_build_comfy_h3_api_prompt_for_request": lambda *a, **kw: {
                k: {**v, "inputs": dict(v.get("inputs") or {})} for k, v in tri_t2va_graph.items()
            },
        }
        self.assertTrue(addon.install_comfy_h3_image_addon(app_globals))
        self.assertIn(addon.TRIPRISM_MODEL_ID, app_globals["MODEL_CATALOG"])
        self.assertIn(addon.TRIPRISM_MODEL_ID, app_globals["BUILTIN_MODEL_IDS"])
        self.assertNotIn(addon.TRIPRISM_MODEL_ID, app_globals["_CACHED_FILE_STATUS_MAP"])

        tri_spec = app_globals["MODEL_CATALOG"][addon.TRIPRISM_MODEL_ID]
        self.assertEqual(tri_spec["repo_id"], addon.TRIPRISM_REPO_ID)
        self.assertEqual(tri_spec["pipeline_arch"], "comfy_h3_10eros_max")
        self.assertEqual(tri_spec["files"][0][0], f"diffusion_models/{addon.TRIPRISM_UNET}")

        tri_pack = next(p for p in app_globals["COMFY_PRESET_WORKFLOW_PACKS"] if p["id"] == addon.TRIPRISM_MODEL_ID)
        self.assertEqual(len(tri_pack["models"]), 4)
        self.assertEqual(tri_pack["models"][-1][1], addon.TRIPRISM_UNET)

        # Prompt for minimax_h3_triprism swaps UNETLoader to TriPRISM BF16, KSamplerSelect to euler, and rewrites t2va.
        tri_prompt = app_globals["_build_comfy_h3_api_prompt_for_request"](
            "comfy_h3_10eros_max",
            SimpleNamespace(model_id="minimax_h3_triprism"),
        )
        self.assertEqual(tri_prompt["1"]["inputs"]["unet_name"], addon.TRIPRISM_UNET)
        self.assertEqual(tri_prompt["1"]["inputs"]["weight_dtype"], "default")
        self.assertEqual(tri_prompt["10"]["inputs"]["sampler_name"], "euler")
        self.assertEqual(tri_prompt["8"]["class_type"], "MiniMaxH3ImageToVideo")
        self.assertEqual(tri_prompt["8"]["inputs"]["vae"], ["4", 0])

        # Prompt for minimax_h3_10eros_max keeps original UNETLoader and lcm sampler.
        eros_prompt = app_globals["_build_comfy_h3_api_prompt_for_request"](
            "comfy_h3_10eros_max",
            SimpleNamespace(model_id="minimax_h3_10eros_max"),
        )
        self.assertEqual(eros_prompt["1"]["inputs"]["unet_name"], "10Eros_Max_8stepTurbo_v1.0_hybrid-int8_HQ.safetensors")
        self.assertEqual(eros_prompt["10"]["inputs"]["sampler_name"], "lcm")

    def test_sulphur3_pih3_registration_and_prompt_patching(self):
        from types import SimpleNamespace
        from backend.colab_runtime import h3_image_comfy_addon as addon

        s3_t2va_graph = {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "s3.safetensors", "weight_dtype": "default"}},
            "2": {"class_type": "MiniMaxH3SigmaShift", "inputs": {"model": ["1", 0], "shift_video": 12.0, "shift_audio": 3.0}},
            "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors", "type": "minimax"}},
            "4": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_video_vae_int8_convrot.safetensors"}},
            "5": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_audio_vae_fp32.safetensors"}},
            "7": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": ""}},
            "8": {"class_type": "MiniMaxH3TextToVideo", "inputs": {"clip": ["3", 0], "prompt": "s3 pih3 test", "width": 1344, "height": 768, "length": 362}},
            "9": {"class_type": "BasicScheduler", "inputs": {"model": ["2", 0], "scheduler": "simple", "steps": 20, "denoise": 1.0}},
            "10": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}},
            "11": {"class_type": "RandomNoise", "inputs": {"noise_seed": 42}},
            "12": {"class_type": "CFGGuider", "inputs": {"model": ["18", 0], "positive": ["8", 0], "negative": ["7", 0], "cfg": 1.0}},
            "13": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["11", 0], "guider": ["12", 0], "sampler": ["10", 0], "sigmas": ["9", 0], "latent_image": ["8", 1]}},
            "14": {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": ["4", 0]}},
            "15": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["13", 0], "vae": ["5", 0]}},
            "16": {"class_type": "CreateVideo", "inputs": {"images": ["14", 0], "audio": ["15", 0], "fps": 24}},
            "17": {"class_type": "LoadH3Corrector", "inputs": {"corrector": "s3_corrector.safetensors"}},
            "18": {"class_type": "ApplyH3Corrector", "inputs": {"model": ["2", 0], "corrector": ["17", 0]}},
            "19": {"class_type": "SaveVideo", "inputs": {"video": ["16", 0], "filename_prefix": "video/test"}},
        }
        rewritten, _ = addon.patch_comfy_h3_video_prompt(s3_t2va_graph)
        # Pure helper with Spark SM120
        spark_graph, ok_spark = addon.patch_comfy_h3_sulphur3_pih3_prompt(
            rewritten, lora_name=addon.PIH3_4STEP_LORA, spark_node_name="MiniMaxH3SparkAttentionSM120", steps=4
        )
        self.assertTrue(ok_spark)
        for dead in ("7", "17", "18"):
            self.assertNotIn(dead, spark_graph)
        self.assertEqual(spark_graph["1"]["inputs"]["unet_name"], "s3.safetensors")
        self.assertEqual(spark_graph["40"]["class_type"], "Load LakonLab Adapter")
        self.assertEqual(spark_graph["40"]["inputs"]["adapter_name"], addon.PIH3_4STEP_LORA)
        self.assertEqual(spark_graph["2"]["inputs"]["model"], ["40", 0])
        self.assertEqual(spark_graph["41"]["class_type"], "MiniMaxH3SparkAttentionSM120")
        self.assertEqual(spark_graph["41"]["inputs"]["model"], ["2", 0])
        self.assertEqual(spark_graph["41"]["inputs"]["steps"], 4)
        self.assertEqual(spark_graph["9"]["class_type"], "pi-Flow Scheduler")
        self.assertEqual(spark_graph["9"]["inputs"]["model"], ["41", 0])
        self.assertEqual(spark_graph["9"]["inputs"]["steps"], 4)
        self.assertEqual(spark_graph["9"]["inputs"]["max_raw_t"], 1.0)
        self.assertEqual(spark_graph["9"]["inputs"]["final_step_size_scale"], 0.5)
        self.assertEqual(spark_graph["10"]["inputs"]["sampler_name"], "euler")
        self.assertEqual(spark_graph["12"]["class_type"], "BasicGuider")
        self.assertEqual(spark_graph["12"]["inputs"]["model"], ["41", 0])
        self.assertEqual(spark_graph["14"]["class_type"], "VAEDecode")
        self.assertEqual(spark_graph["15"]["class_type"], "VAEDecodeAudio")
        self.assertEqual(spark_graph["8"]["class_type"], "MiniMaxH3ImageToVideo")

        # Pure helper fallback to dense when spark_node_name is empty
        dense_graph, ok_dense = addon.patch_comfy_h3_sulphur3_pih3_prompt(
            rewritten, lora_name=addon.PIH3_4STEP_LORA, spark_node_name="", steps=4
        )
        self.assertTrue(ok_dense)
        self.assertNotIn("41", dense_graph)
        self.assertEqual(dense_graph["9"]["inputs"]["model"], ["2", 0])
        self.assertEqual(dense_graph["12"]["inputs"]["model"], ["2", 0])

        # Registration in addon metadata
        app_globals = {
            "MODEL_CATALOG": {},
            "COMFY_PRESET_WORKFLOW_PACKS": [],
            "BUILTIN_MODEL_IDS": set(),
            "_CACHED_FILE_STATUS_MAP": {addon.SULPHUR3_PIH3_MODEL_ID: (1.0, {})},
        }
        self.assertTrue(addon.install_comfy_h3_image_addon(app_globals))
        self.assertIn(addon.SULPHUR3_PIH3_MODEL_ID, app_globals["MODEL_CATALOG"])
        self.assertIn(addon.SULPHUR3_PIH3_MODEL_ID, app_globals["BUILTIN_MODEL_IDS"])
        self.assertNotIn(addon.SULPHUR3_PIH3_MODEL_ID, app_globals["_CACHED_FILE_STATUS_MAP"])
        s3pi_spec = app_globals["MODEL_CATALOG"][addon.SULPHUR3_PIH3_MODEL_ID]
        self.assertEqual(s3pi_spec["repo_id"], addon.SULPHUR3_REPO_ID)
        self.assertEqual(s3pi_spec["pipeline_arch"], "comfy_h3_sulphur3")
        self.assertEqual(len(s3pi_spec["files"]), 5)
        self.assertTrue(any(f"loras/{addon.PIH3_4STEP_LORA}" == rel for rel, _ in s3pi_spec["files"]))
        s3pi_pack = next(p for p in app_globals["COMFY_PRESET_WORKFLOW_PACKS"] if p["id"] == addon.SULPHUR3_PIH3_MODEL_ID)
        self.assertEqual(len(s3pi_pack["models"]), 5)
        self.assertEqual(s3pi_pack["custom_nodes"][0]["name"], "ComfyUI-piFlow")

    def test_live_speed_hf_downloader_publishes_speed_and_eta(self):
        from backend.colab_runtime import h3_image_comfy_addon as addon

        payload_bytes = b"TriPRISM_test_weights_" * 512  # ~11 KB
        total_len = len(payload_bytes)
        touches = []

        class _FakeResp:
            def __init__(self, data: bytes, headers: dict[str, str], url: str = "https://cdn.example.invalid/blob"):
                self._data = data
                self._pos = 0
                self.headers = headers
                self._url = url

            def geturl(self) -> str:
                return self._url

            def read(self, n: int = -1) -> bytes:
                if n is None or n < 0:
                    out = self._data[self._pos :]
                    self._pos = len(self._data)
                    return out
                out = self._data[self._pos : self._pos + n]
                self._pos += len(out)
                return out

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class _FakeOpener:
            def open(self, req, timeout=20):
                return _FakeResp(b"", {"Content-Range": f"bytes 0-0/{total_len}"})

        def _fake_urlopen(req, timeout=60):
            rng = req.get_header("Range") or ""
            m = re.match(r"bytes=(\d+)-(\d+)", rng)
            start_b = int(m.group(1))
            end_b = int(m.group(2))
            return _FakeResp(payload_bytes[start_b : end_b + 1], {})

        app_globals = {
            "MODEL_CATALOG": {},
            "COMFY_PRESET_WORKFLOW_PACKS": [],
            "COMFYUI_STATE": {"is_downloading_weight": True, "progress": 0.635, "status_message": "[4/4] 准备下载..."},
            "MODEL_DOWNLOAD_STATE": {"is_downloading": True, "progress": 0.635, "message": "[4/4] 准备下载..."},
            "touch_activity": lambda: touches.append(1),
            "fast_parallel_hf_download": lambda **kw: "fallback_should_not_run",
        }
        self.assertTrue(addon.install_comfy_h3_image_addon(app_globals))

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(addon, "_FAST_PARALLEL_MIN_BYTES", 1024),
                mock.patch.object(addon.urllib.request, "build_opener", return_value=_FakeOpener()),
                mock.patch.object(addon.urllib.request, "urlopen", side_effect=_fake_urlopen),
            ):
                out_path = app_globals["fast_parallel_hf_download"](
                    repo_id=addon.TRIPRISM_REPO_ID,
                    filename=addon.TRIPRISM_UNET,
                    dest_dir=tmp,
                    num_connections=2,
                )
            self.assertEqual(Path(out_path).read_bytes(), payload_bytes)
            msg_comfy = app_globals["COMFYUI_STATE"]["status_message"]
            msg_dl = app_globals["MODEL_DOWNLOAD_STATE"]["message"]
            self.assertEqual(msg_comfy, msg_dl)
            self.assertTrue(msg_comfy.startswith("[4/4] 正在下载 "))
            self.assertRegex(msg_comfy, r"\d+(?:\.\d+)?\s*[KMGT]?B/s")
            self.assertIn("100%", msg_comfy)

    def test_tara_motion_transfer_addon_stages_images_allows_video_only_multiref_and_installs_nodes(self):
        from types import SimpleNamespace
        from PIL import Image
        from backend.colab_runtime import h3_image_comfy_addon as addon

        tara_graph = {
            "2": {"class_type": "MiniMaxH3SigmaShift", "inputs": {"model": ["1", 0]}},
            "29": {"class_type": "VHS_LoadVideo", "inputs": {"video": "guide.mp4"}},
            "32": {"class_type": "BFSMiniMaxH3NativeTemporal", "inputs": {"model": ["2", 0], "strength": 2.0}},
            "8": {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": {"ref_videos.ref_video_0": ["29", 0]}},
        }

        with tempfile.TemporaryDirectory() as tmp:
            has_nodes = {"BFSMiniMaxH3NativeTemporal": False, "VHS_LoadVideo": False}
            install_calls = []
            restart_calls = []
            seen_refs = []
            seen_async_reqs = []

            def fake_json_req(url, payload=None, timeout=5.0):
                for cls_name, loaded in has_nodes.items():
                    if f"/object_info/{cls_name}" in url:
                        return {cls_name: {"input": {"required": {}}}} if loaded else {}
                return {}

            def fake_start_comfy(unload_existing=False, force_restart=False):
                restart_calls.append((unload_existing, force_restart))
                has_nodes["BFSMiniMaxH3NativeTemporal"] = True
                has_nodes["VHS_LoadVideo"] = True
                return True, "ok"

            def fake_vid_builder(*args, **kwargs):
                seen_refs.append(list(kwargs.get("ref_image_filenames") or []))
                return {k: {**v, "inputs": dict(v.get("inputs") or {})} for k, v in tara_graph.items()}

            app_globals = {
                "COMFY_BACKEND": 28188,
                "COMFYUI_STATE": {"local_port": 28188, "is_running": True},
                "MODEL_CATALOG": {},
                "COMFY_PRESET_WORKFLOW_PACKS": [
                    {
                        "id": "minimax_h3_ref2va_tara",
                        "models": [],
                        "workflows": [],
                        "custom_nodes": [{"type": "git", "name": "ComfyUI-BFSNodes", "url": "https://example.invalid/bfs.git", "subdir": "ComfyUI-BFSNodes"}],
                    }
                ],
                "_comfy_api_json_request": fake_json_req,
                "start_comfyui_core": fake_start_comfy,
                "_install_comfy_pack_custom_nodes": lambda c, p, specs: install_calls.append(list(specs)) or True,
                "_resolve_comfyui_persistence_paths": lambda: (tmp, tmp, "local_only", "SSD", False),
                "decode_base64_image": lambda raw: Image.new("RGB", (8, 8)) if raw else None,
                "_build_comfy_h3_api_prompt_for_request": fake_vid_builder,
                "_run_async_generation_job": lambda jid, r: seen_async_reqs.append((jid, list(r.ref_images_base64 or []))),
            }
            self.assertTrue(addon.install_comfy_h3_image_addon(app_globals))

            # 1) Video-only multiref request gets [""] sentinel so upstream validation passes cleanly.
            video_only_req = SimpleNamespace(
                model_id="minimax_h3_10eros_max",
                task_mode="multiref",
                ref_video_base64="VklERU8=",
                ref_images_base64=None,
                first_frame_base64=None,
                last_frame_base64=None,
                ref_audio_base64=None,
            )
            app_globals["_run_async_generation_job"]("job_vonly", video_only_req)
            self.assertEqual(seen_async_reqs[-1], ("job_vonly", [""]))

            # 2) motion_transfer with empty ref_image_filenames saves req.ref_images_base64 into input_dir
            # and installs both ComfyUI-BFSNodes and ComfyUI-VideoHelperSuite in a single restart.
            tara_req = SimpleNamespace(
                model_id="minimax_h3_ref2va_tara",
                task_mode="motion_transfer",
                ref_images_base64=["QUFBQQ=="],
                first_frame_base64=None,
                last_frame_base64=None,
            )
            app_globals["_build_comfy_h3_api_prompt_for_request"](
                pipeline_arch="comfy_h3_ref2va_tara",
                req=tara_req,
                ref_image_filenames=[],
            )
            self.assertEqual(len(seen_refs), 1)
            self.assertEqual(len(seen_refs[0]), 1)
            self.assertTrue((Path(tmp) / "input" / seen_refs[0][0]).is_file())
            self.assertEqual(len(install_calls), 1)
            installed_names = {item["name"] for item in install_calls[0]}
            self.assertEqual(installed_names, {"ComfyUI-BFSNodes", "ComfyUI-VideoHelperSuite"})
            self.assertEqual(restart_calls, [(False, True)])

    def test_h3_image_chenxing_lora_graph_deployer_env_and_multisource_download(self):
        import io
        import json
        import struct
        import types
        from backend.colab_runtime import h3_image_comfy_addon as addon

        def make_safetensors_bytes(payload_len: int = 2048) -> bytes:
            hdr = json.dumps({"__metadata__": {"format": "pt"}}).encode("utf-8")
            return struct.pack("<Q", len(hdr)) + hdr + (b"\x01" * payload_len)

        # 1) build_comfy_h3_image_prompt wires LoraLoaderModelOnly when enabled and omits when empty/0.
        g_on = addon.build_comfy_h3_image_prompt(
            prompt="portrait",
            width=2048,
            height=2048,
            seed=7,
            lora_name=addon.H3_IMAGE_CHENXING_LORA,
            lora_strength=0.8,
        )
        self.assertEqual(g_on["10"]["class_type"], "LoraLoaderModelOnly")
        self.assertEqual(g_on["10"]["inputs"]["model"], ["1", 0])
        self.assertEqual(g_on["10"]["inputs"]["lora_name"], addon.H3_IMAGE_CHENXING_LORA)
        self.assertAlmostEqual(g_on["10"]["inputs"]["strength_model"], 0.8)
        self.assertEqual(g_on["29"]["inputs"]["model"], ["10", 0])
        self.assertEqual(g_on["30"]["inputs"]["model"], ["10", 0])

        g_zero = addon.build_comfy_h3_image_prompt(
            prompt="portrait",
            width=2048,
            height=2048,
            seed=7,
            lora_name=addon.H3_IMAGE_CHENXING_LORA,
            lora_strength=0.0,
        )
        self.assertNotIn("10", g_zero)
        self.assertEqual(g_zero["29"]["inputs"]["model"], ["1", 0])

        # 2) parse_h3_image_options defaults, explicit toggle off, and strength clamping.
        self.assertEqual(addon.parse_h3_image_options(None), {"lora_enabled": True, "lora_strength": 0.8})
        req_custom = types.SimpleNamespace(
            soundscape_prompt=addon.H3_IMAGE_OPTS_PREFIX + json.dumps({"lora_enabled": False, "lora_strength": 2.4})
        )
        self.assertEqual(addon.parse_h3_image_options(req_custom), {"lora_enabled": False, "lora_strength": 1.5})

        # 3) Deployer injects CANVASHUB_H3_IMAGE_LORA_GDRIVE_ID into remote child_env when configured.
        staged_contents = mock.Mock()
        staged = deployer._stage_password_and_build_code(
            staged_contents,
            "b" * 32,
            20,
            deployer._REMOTE_LAUNCH_AND_POLL,
            h3_image_lora_gdrive_id="driveFileId123",
        )
        self.assertIn("H3_IMAGE_LORA_GDRIVE_ID = 'driveFileId123'", staged)
        self.assertIn('child_env["CANVASHUB_H3_IMAGE_LORA_GDRIVE_ID"]', deployer._REMOTE_LAUNCH_AND_POLL)

        # 4) Multi-source downloader tries Google Drive first, strips HF_TOKEN, and falls back to ModelScope on HTML.
        st_bytes = make_safetensors_bytes(4096)
        seen_headers: list[tuple[str, dict[str, str]]] = []

        class _MockResp:
            def __init__(self, body: bytes, headers: dict[str, str], url: str, status: int = 200):
                self._buf = io.BytesIO(body)
                self.headers = headers
                self._url = url
                self.status = status

            def geturl(self):
                return self._url

            def read(self, n=-1):
                return self._buf.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        # Case A: Google Drive returns 200 direct safetensors stream; ModelScope not touched.
        class _OpenerGDriveOK:
            def open(self, req, timeout=25):
                seen_headers.append((req.full_url, {k.lower(): v for k, v in req.header_items()}))
                return _MockResp(
                    st_bytes,
                    {"Content-Type": "application/octet-stream", "Content-Length": str(len(st_bytes))},
                    req.full_url,
                    status=200,
                )

        app_g = {"MODEL_CATALOG": {}, "COMFY_PRESET_WORKFLOW_PACKS": [], "fast_parallel_hf_download": lambda **kw: "hf"}
        addon.install_comfy_h3_image_addon(app_g)
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.dict(os.environ, {"CANVASHUB_H3_IMAGE_LORA_GDRIVE_ID": "gd_id_ok", "HF_TOKEN": "hf_secret"}),
                mock.patch.object(addon.urllib.request, "build_opener", return_value=_OpenerGDriveOK()),
            ):
                p_ok = app_g["fast_parallel_hf_download"](
                    repo_id=addon.H3_IMAGE_CHENXING_LORA_REPO_SPEC,
                    filename=addon.H3_IMAGE_CHENXING_LORA_MS_FILE,
                    dest_dir=tmp,
                    hf_token="hf_secret",
                )
            self.assertEqual(Path(p_ok).read_bytes(), st_bytes)
            self.assertEqual(len(seen_headers), 1)
            self.assertIn("drive.usercontent.google.com/download?id=gd_id_ok", seen_headers[0][0])
            self.assertNotIn("authorization", seen_headers[0][1])

        # Case B: Google Drive returns HTML warning page -> falls back to ModelScope URL-encoded path.
        seen_headers.clear()

        class _OpenerFallbackMS:
            def open(self, req, timeout=25):
                seen_headers.append((req.full_url, {k.lower(): v for k, v in req.header_items()}))
                if "drive.usercontent.google.com" in req.full_url:
                    return _MockResp(b"<html>quota</html>", {"Content-Type": "text/html"}, req.full_url, status=200)
                return _MockResp(
                    st_bytes,
                    {"Content-Type": "application/octet-stream", "Content-Length": str(len(st_bytes))},
                    req.full_url,
                    status=200,
                )

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.dict(os.environ, {"CANVASHUB_H3_IMAGE_LORA_GDRIVE_ID": "gd_quota"}),
                mock.patch.object(addon.urllib.request, "build_opener", return_value=_OpenerFallbackMS()),
            ):
                p_fb = app_g["fast_parallel_hf_download"](
                    repo_id=addon.H3_IMAGE_CHENXING_LORA_REPO_SPEC,
                    filename=addon.H3_IMAGE_CHENXING_LORA_MS_FILE,
                    dest_dir=tmp,
                    hf_token="hf_secret",
                )
            self.assertEqual(Path(p_fb).read_bytes(), st_bytes)
            self.assertEqual(len(seen_headers), 2)
            self.assertIn("modelscope.cn/models/KookYan/KOOK-Minimax-H3-image-chenxing-AIGC/resolve/master/", seen_headers[1][0])
            self.assertNotIn("authorization", seen_headers[1][1])

        # Case C: On-demand download during inference attaches LoraLoaderModelOnly, while explicit off skips it.
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = Path(tmp) / "ComfyUI"
            (comfy_root / "input").mkdir(parents=True)
            out_dir = comfy_root / "output" / "image"
            out_dir.mkdir(parents=True)
            big = Image.new("RGB", (256, 256))
            big.putdata([(i % 255, (i * 5) % 255, (i * 11) % 255) for i in range(256 * 256)])
            big.save(out_dir / "out.png")

            submitted_prompts = []
            dl_calls = []

            def fake_dl(repo_id, filename, dest_dir, hf_token="", num_connections=8):
                dl_calls.append((repo_id, filename, dest_dir))
                out = Path(dest_dir) / filename
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(st_bytes)
                return str(out)

            def fake_json(url, payload=None, timeout=10.0):
                if "/object_info/LoraLoaderModelOnly" in url:
                    return {"LoraLoaderModelOnly": {"input": {"required": {"lora_name": [[addon.H3_IMAGE_CHENXING_LORA]]}}}}
                if url.endswith("/prompt"):
                    submitted_prompts.append(payload["prompt"])
                    return {"prompt_id": f"pid-{len(submitted_prompts)}"}
                if "/history/" in url:
                    return {
                        url.rsplit("/", 1)[-1]: {
                            "status": {"completed": True, "status_str": "success"},
                            "outputs": {"9": {"images": [{"filename": "out.png", "subfolder": "image", "type": "output"}]}},
                        }
                    }
                return {}

            inf_globals = {
                "COMFY_BACKEND": 28188,
                "COMFY_PRESET_WORKFLOW_PACKS": [],
                "MODEL_CATALOG": {},
                "_CACHED_FILE_STATUS_MAP": {"minimax_h3_image": (1.0, {})},
                "_comfy_api_json_request": fake_json,
                "_resolve_comfyui_persistence_paths": lambda: (str(comfy_root), str(comfy_root), "local_only", "SSD", False),
                "fast_parallel_hf_download": fake_dl,
                "_run_async_generation_job": lambda jid, r: inf_globals["run_minimax_h3_image_inference"](
                    {"port": 28188}, "studio portrait", 2048, 2048, 42
                ),
            }
            addon.install_comfy_h3_image_addon(inf_globals)
            inf_globals["fast_parallel_hf_download"] = fake_dl

            with mock.patch("backend.colab_runtime.h3_image_comfy_addon.time.sleep", return_value=None):
                inf_globals["_run_async_generation_job"]("j-lora-on", types.SimpleNamespace())
                self.assertEqual(len(dl_calls), 1)
                self.assertTrue((comfy_root / "models" / "loras" / addon.H3_IMAGE_CHENXING_LORA).is_file())
                self.assertEqual(submitted_prompts[-1]["10"]["class_type"], "LoraLoaderModelOnly")
                self.assertEqual(submitted_prompts[-1]["29"]["inputs"]["model"], ["10", 0])

                # Toggle off skips node 10 without downloading or injecting LoRA.
                req_off = types.SimpleNamespace(
                    soundscape_prompt=addon.H3_IMAGE_OPTS_PREFIX + json.dumps({"lora_enabled": False, "lora_strength": 0.8})
                )
                inf_globals["_run_async_generation_job"]("j-lora-off", req_off)
                self.assertNotIn("10", submitted_prompts[-1])
                self.assertEqual(submitted_prompts[-1]["29"]["inputs"]["model"], ["1", 0])

    def test_universal_spark_h3_prompt_patching_and_auto_injection(self):
        import sys
        import types
        from backend.colab_runtime import h3_image_comfy_addon as addon

        def _make_8step_graph(*, unet="10Eros_Max_8stepTurbo_v1.0_hybrid-int8_HQ.safetensors", sampler="lcm", with_bfs=False):
            g = {
                "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
                "2": {"class_type": "MiniMaxH3SigmaShift", "inputs": {"model": ["1", 0], "shift_video": 12.0, "shift_audio": 3.0}},
                "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl.safetensors", "type": "minimax"}},
                "4": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_video_vae_int8_convrot.safetensors"}},
                "5": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_audio_vae_fp32.safetensors"}},
                "8": {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": {"clip": ["3", 0], "vae": ["4", 0], "audio_vae": ["5", 0], "prompt": "demo", "width": 1056, "height": 608, "length": 124}},
                "9": {"class_type": "BasicScheduler", "inputs": {"model": ["2", 0], "scheduler": "simple", "steps": 8, "denoise": 1.0}},
                "10": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": sampler}},
                "12": {"class_type": "BasicGuider", "inputs": {"model": ["2", 0], "conditioning": ["8", 0]}},
            }
            if with_bfs:
                g["32"] = {
                    "class_type": "BFSMiniMaxH3NativeTemporal",
                    "inputs": {"model": ["2", 0], "attention_backend": "flash partitions (no compile)"},
                }
                g["9"]["inputs"]["model"] = ["32", 0]
                g["12"]["inputs"]["model"] = ["32", 0]
            return g

        # 1) 10Eros-Max / TriPRISM (8-step): fidelity + 20% warmup, rewires BasicScheduler & BasicGuider.
        eros_graph = _make_8step_graph()
        eros_patched, ok_eros = addon.patch_comfy_h3_spark_attention_prompt(
            eros_graph, spark_node_name="MiniMaxH3SparkAttentionSM120", steps=8
        )
        self.assertTrue(ok_eros)
        self.assertEqual(eros_patched["41"]["class_type"], "MiniMaxH3SparkAttentionSM120")
        self.assertEqual(eros_patched["41"]["inputs"]["model"], ["2", 0])
        self.assertEqual(eros_patched["41"]["inputs"]["mode"], "fidelity")
        self.assertEqual(eros_patched["41"]["inputs"]["warmup_mode"], "warmup_ratio")
        self.assertAlmostEqual(eros_patched["41"]["inputs"]["warmup_ratio"], 0.2)
        self.assertEqual(eros_patched["41"]["inputs"]["steps"], 8)
        self.assertEqual(eros_patched["41"]["inputs"]["sparse_scope"], "target-video")
        self.assertFalse(eros_patched["41"]["inputs"]["strict"])
        self.assertEqual(eros_patched["9"]["inputs"]["model"], ["41", 0])
        self.assertEqual(eros_patched["12"]["inputs"]["model"], ["41", 0])

        # Idempotent / skip when Spark node is already in the graph (e.g. Sulphur-3 pi-H3 1.5).
        s3_t2va = {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "s3.safetensors"}},
            "2": {"class_type": "MiniMaxH3SigmaShift", "inputs": {"model": ["1", 0], "shift_video": 12.0, "shift_audio": 3.0}},
            "4": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_video_vae_int8_convrot.safetensors"}},
            "8": {"class_type": "MiniMaxH3ImageToVideo", "inputs": {"clip": ["3", 0], "vae": ["4", 0], "prompt": "p"}},
            "9": {"class_type": "BasicScheduler", "inputs": {"model": ["2", 0], "steps": 20}},
            "10": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}},
            "12": {"class_type": "CFGGuider", "inputs": {"model": ["18", 0], "positive": ["8", 0], "cfg": 1.0}},
            "17": {"class_type": "LoadH3Corrector", "inputs": {"corrector": "s3_corrector.safetensors"}},
            "18": {"class_type": "ApplyH3Corrector", "inputs": {"model": ["2", 0], "corrector": ["17", 0]}},
        }
        pih3_graph, _ = addon.patch_comfy_h3_sulphur3_pih3_prompt(
            s3_t2va, lora_name=addon.PIH3_4STEP_LORA, spark_node_name="MiniMaxH3SparkAttentionSM120", steps=4
        )
        pih3_again, ok_again = addon.patch_comfy_h3_spark_attention_prompt(
            pih3_graph, spark_node_name="MiniMaxH3SparkAttentionSM120"
        )
        self.assertFalse(ok_again)
        self.assertIs(pih3_again, pih3_graph)
        self.assertEqual(pih3_graph["41"]["inputs"]["mode"], "speed")
        self.assertEqual(pih3_graph["41"]["inputs"]["warmup_ratio"], 0.0)

        # 2) Sulphur-3 with ApplyH3Corrector (20-step): rewires BasicScheduler + ApplyH3Corrector, keeps CFGGuider -> ["18", 0].
        s3_spark, ok_s3 = addon.patch_comfy_h3_spark_attention_prompt(
            s3_t2va, spark_node_name="MiniMaxH3SparkAttentionSM120", steps=20
        )
        self.assertTrue(ok_s3)
        self.assertEqual(s3_spark["41"]["inputs"]["steps"], 20)
        self.assertEqual(s3_spark["41"]["inputs"]["mode"], "fidelity")
        self.assertAlmostEqual(s3_spark["41"]["inputs"]["warmup_ratio"], 0.2)
        self.assertEqual(s3_spark["9"]["inputs"]["model"], ["41", 0])
        self.assertEqual(s3_spark["18"]["inputs"]["model"], ["41", 0])
        self.assertEqual(s3_spark["12"]["inputs"]["model"], ["18", 0])

        # 3) Skips cleanly when BFSMiniMaxH3NativeTemporal is present (TARA motion transfer).
        tara_bfs = _make_8step_graph(with_bfs=True)
        tara_out, ok_bfs = addon.patch_comfy_h3_spark_attention_prompt(
            tara_bfs, spark_node_name="MiniMaxH3SparkAttentionSM120"
        )
        self.assertFalse(ok_bfs)
        self.assertIs(tara_out, tara_bfs)
        self.assertNotIn("41", tara_out)

        # 4) End-to-end _wrapped_build_comfy_h3_api_prompt_for_request across models + safe fallback + negative install cache.
        fake_torch_sm120 = types.ModuleType("torch")
        fake_torch_sm120.cuda = types.SimpleNamespace(
            is_available=lambda: True,
            get_device_capability=lambda _idx=0: (12, 0),
        )
        spark_loaded = [True]

        def _fake_json(url, payload=None, timeout=5.0):
            if "/object_info/MiniMaxH3SparkAttentionSM120" in url:
                return {"MiniMaxH3SparkAttentionSM120": {"input": {"required": {}}}} if spark_loaded[0] else {}
            if "/object_info/LoadH3Corrector" in url:
                return {"LoadH3Corrector": {"input": {"required": {}}}}
            if "/object_info/BFSMiniMaxH3NativeTemporal" in url:
                return {"BFSMiniMaxH3NativeTemporal": {"input": {"required": {}}}}
            return {}

        def _fake_builder(pipeline_arch, req=None, *_args, **_kwargs):
            mid = str(getattr(req, "model_id", "") or "")
            if pipeline_arch == "comfy_h3_sulphur3":
                return {k: {**v, "inputs": dict(v["inputs"])} for k, v in s3_t2va.items()}
            with_bfs = mid == "minimax_h3_ref2va_tara" and getattr(req, "task_mode", "") == "motion_transfer"
            return _make_8step_graph(with_bfs=with_bfs)

        app_globals = {
            "COMFY_BACKEND": 28188,
            "COMFYUI_STATE": {"local_port": 28188, "is_running": True},
            "MODEL_CATALOG": {},
            "COMFY_PRESET_WORKFLOW_PACKS": [],
            "_comfy_api_json_request": _fake_json,
            "_build_comfy_h3_api_prompt_for_request": _fake_builder,
        }
        self.assertTrue(addon.install_comfy_h3_image_addon(app_globals))
        wrapped = app_globals["_build_comfy_h3_api_prompt_for_request"]

        with mock.patch.dict(sys.modules, {"torch": fake_torch_sm120}):
            p_tri = wrapped("comfy_h3_10eros_max", types.SimpleNamespace(model_id="minimax_h3_triprism", num_inference_steps=8))
            self.assertEqual(p_tri["41"]["class_type"], "MiniMaxH3SparkAttentionSM120")
            self.assertEqual(p_tri["1"]["inputs"]["unet_name"], addon.TRIPRISM_UNET)
            self.assertEqual(p_tri["9"]["inputs"]["model"], ["41", 0])
            self.assertEqual(p_tri["12"]["inputs"]["model"], ["41", 0])

            p_eros = wrapped("comfy_h3_10eros_max", types.SimpleNamespace(model_id="minimax_h3_10eros_max", num_inference_steps=8))
            self.assertEqual(p_eros["41"]["class_type"], "MiniMaxH3SparkAttentionSM120")
            self.assertEqual(p_eros["9"]["inputs"]["model"], ["41", 0])

            p_s3 = wrapped("comfy_h3_sulphur3", types.SimpleNamespace(model_id="minimax_h3_sulphur3", num_inference_steps=20))
            self.assertEqual(p_s3["41"]["class_type"], "MiniMaxH3SparkAttentionSM120")
            self.assertEqual(p_s3["41"]["inputs"]["steps"], 20)
            self.assertEqual(p_s3["18"]["inputs"]["model"], ["41", 0])
            self.assertEqual(p_s3["12"]["inputs"]["model"], ["18", 0])

            p_tara_multi = wrapped(
                "comfy_h3_ref2va_tara",
                types.SimpleNamespace(model_id="minimax_h3_ref2va_tara", task_mode="multiref", num_inference_steps=8),
            )
            self.assertEqual(p_tara_multi["41"]["class_type"], "MiniMaxH3SparkAttentionSM120")

            p_tara_motion = wrapped(
                "comfy_h3_ref2va_tara",
                types.SimpleNamespace(model_id="minimax_h3_ref2va_tara", task_mode="motion_transfer", num_inference_steps=8),
            )
            self.assertNotIn("41", p_tara_motion)
            self.assertEqual(p_tara_motion["9"]["inputs"]["model"], ["32", 0])

        # Safe fallback when CUDA is unavailable
        fake_torch_cpu = types.ModuleType("torch")
        fake_torch_cpu.cuda = types.SimpleNamespace(is_available=lambda: False)
        with mock.patch.dict(sys.modules, {"torch": fake_torch_cpu}):
            p_cpu = wrapped("comfy_h3_10eros_max", types.SimpleNamespace(model_id="minimax_h3_triprism", num_inference_steps=8))
            self.assertNotIn("41", p_cpu)
            self.assertEqual(p_cpu["9"]["inputs"]["model"], ["2", 0])

        # Negative install caching: one failed Spark install prevents retry on subsequent prompts.
        with tempfile.TemporaryDirectory() as tmp:
            install_attempts = []
            spark_loaded[0] = False
            fail_globals = {
                "COMFY_BACKEND": 28188,
                "COMFYUI_STATE": {"local_port": 28188, "is_running": True},
                "MODEL_CATALOG": {},
                "COMFY_PRESET_WORKFLOW_PACKS": [],
                "_comfy_api_json_request": _fake_json,
                "_resolve_comfyui_persistence_paths": lambda: (tmp, tmp, "local_only", "SSD", False),
                "_install_comfy_pack_custom_nodes": lambda *_a, **_kw: install_attempts.append("install") or True,
                "start_comfyui_core": lambda **_kw: (False, "spark missing after restart"),
                "_build_comfy_h3_api_prompt_for_request": _fake_builder,
            }
            self.assertTrue(addon.install_comfy_h3_image_addon(fail_globals))
            fail_wrapped = fail_globals["_build_comfy_h3_api_prompt_for_request"]
            fake_sys = types.SimpleNamespace(platform="linux", executable=sys.executable)
            with (
                mock.patch.dict(sys.modules, {"torch": fake_torch_sm120}),
                mock.patch.object(addon, "os", types.SimpleNamespace(name="posix", path=os.path)),
                mock.patch.object(addon, "sys", fake_sys),
            ):
                p1 = fail_wrapped("comfy_h3_10eros_max", types.SimpleNamespace(model_id="minimax_h3_triprism", num_inference_steps=8))
                p2 = fail_wrapped("comfy_h3_10eros_max", types.SimpleNamespace(model_id="minimax_h3_10eros_max", num_inference_steps=8))
            self.assertNotIn("41", p1)
            self.assertNotIn("41", p2)
            self.assertEqual(len(install_attempts), 1)

    def test_comfy_error_extraction_and_multiref_vram_guard(self):
        import sys
        import types
        from PIL import Image
        from backend.colab_runtime import h3_image_comfy_addon as addon

        # 1) _format_comfy_history_error pulls root execution_error instead of leading execution_start noise.
        oom_status = {
            "status_str": "error",
            "messages": [
                ["execution_start", {"prompt_id": "p1", "timestamp": 1}],
                ["execution_cached", {"nodes": ["1", "2", "3", "10", "30", "36"], "prompt_id": "p1"}],
                [
                    "execution_error",
                    {
                        "node_id": "5",
                        "node_type": "MiniMaxH3ImageConditioning",
                        "exception_type": "torch.OutOfMemoryError",
                        "exception_message": (
                            "CUDA out of memory. Tried to allocate 858.00 MiB.\n\n"
                            "TIPS: If the workflow worked before reduce batch_size."
                        ),
                    },
                ],
            ],
        }
        msg_oom = addon._format_comfy_history_error(oom_status)
        self.assertIn("OOM @ MiniMaxH3ImageConditioning#5", msg_oom)
        self.assertIn("CUDA out of memory. Tried to allocate 858.00 MiB.", msg_oom)
        self.assertNotIn("TIPS:", msg_oom)
        self.assertNotIn("execution_start", msg_oom)

        val_msg = addon._format_comfy_history_error(
            {
                "messages": [
                    ["execution_start", {"prompt_id": "p2"}],
                    [
                        "execution_error",
                        {
                            "node_id": "9",
                            "node_type": "SaveImage",
                            "exception_type": "ValueError",
                            "exception_message": "bad image dimensions",
                        },
                    ],
                ]
            }
        )
        self.assertEqual(val_msg, "ComfyUI 节点执行失败 (SaveImage#9 · ValueError): bad image dimensions")
        self.assertIn("execution_start", addon._format_comfy_history_error({"messages": [["execution_start", {}]]}))

        # 2) install_comfy_h3_image_addon strips --highvram while keeping --disable-mmap and --fast.
        launch_globals = {
            "MODEL_CATALOG": {},
            "COMFY_PRESET_WORKFLOW_PACKS": [],
            "_build_comfyui_launch_cmd": lambda *a, **kw: [
                "/usr/bin/python3",
                "main.py",
                "--port",
                "28188",
                "--highvram",
                "--disable-mmap",
                "--fast",
            ],
        }
        self.assertTrue(addon.install_comfy_h3_image_addon(launch_globals))
        cmd = launch_globals["_build_comfyui_launch_cmd"]()
        self.assertNotIn("--highvram", cmd)
        self.assertIn("--disable-mmap", cmd)
        self.assertIn("--fast", cmd)

        # 3) Multiref pre-flight restarts --highvram ComfyUI, frees tight VRAM when needed, skips for 1-ref,
        # and propagates clean OOM errors from /history.
        ref_imgs = [Image.new("RGB", (64, 64), (i * 40, 20, 80)) for i in range(4)]
        with tempfile.TemporaryDirectory() as tmp:
            comfy_root = Path(tmp) / "ComfyUI"
            (comfy_root / "input").mkdir(parents=True)
            out_dir = comfy_root / "output" / "image"
            out_dir.mkdir(parents=True)
            out_img = Image.new("RGB", (256, 256))
            out_img.putdata([(i % 255, (i * 5) % 255, (i * 11) % 255) for i in range(256 * 256)])
            out_img.save(out_dir / "ok.png")

            state = {
                "argv": ["/content/ComfyUI/main.py", "--highvram", "--fast"],
                "free_gb": 40.0,
                "error_mode": False,
                "restarts": [],
                "frees": [],
            }

            def fake_json(url, payload=None, timeout=10.0):
                if url.endswith("/system_stats"):
                    return {"system": {"argv": list(state["argv"])}}
                if url.endswith("/free"):
                    state["frees"].append(payload)
                    return {}
                if url.endswith("/prompt"):
                    return {"prompt_id": "pid-guard"}
                if "/history/" in url:
                    if state["error_mode"]:
                        return {"pid-guard": {"status": oom_status, "outputs": {}}}
                    return {
                        "pid-guard": {
                            "status": {"completed": True, "status_str": "success"},
                            "outputs": {"9": {"images": [{"filename": "ok.png", "subfolder": "image", "type": "output"}]}},
                        }
                    }
                return {}

            def fake_start_comfy(unload_existing=False, force_restart=False):
                state["restarts"].append((unload_existing, force_restart))
                state["argv"] = ["/content/ComfyUI/main.py", "--fast"]
                return True, "restarted"

            fake_torch = types.ModuleType("torch")
            fake_torch.cuda = types.SimpleNamespace(
                is_available=lambda: True,
                mem_get_info=lambda _dev="cuda": (int(state["free_gb"] * (1024 ** 3)), int(95 * (1024 ** 3))),
                get_device_capability=lambda _idx=0: (12, 0),
                backends=None,
            )

            app_g = {
                "COMFY_BACKEND": 28188,
                "COMFYUI_STATE": {"local_port": 28188, "is_running": True},
                "MODEL_CATALOG": {},
                "COMFY_PRESET_WORKFLOW_PACKS": [],
                "_comfy_api_json_request": fake_json,
                "start_comfyui_core": fake_start_comfy,
                "_resolve_comfyui_persistence_paths": lambda: (str(comfy_root), str(comfy_root), "local_only", "SSD", False),
            }
            self.assertTrue(addon.install_comfy_h3_image_addon(app_g))
            app_g["_ACTIVATED_CTX"] = None
            req_off = types.SimpleNamespace(
                soundscape_prompt=addon.H3_IMAGE_OPTS_PREFIX + '{"lora_enabled": false, "lora_strength": 0.0}'
            )
            addon._ACTIVE_JOB_CTX.req = req_off
            try:
                with (
                    mock.patch.dict(sys.modules, {"torch": fake_torch}),
                    mock.patch("backend.colab_runtime.h3_image_comfy_addon.time.sleep", return_value=None),
                ):
                    # A: 4 refs while --highvram -> restarts ComfyUI once (no redundant /free needed after restart)
                    res_a = app_g["run_minimax_h3_image_inference"]({"port": 28188}, "p", 2048, 2048, 1, ref_images=ref_imgs)
                    self.assertEqual(res_a.size, (256, 256))
                    self.assertEqual(state["restarts"], [(False, True)])
                    self.assertEqual(state["frees"], [])

                    # B: 4 refs with no --highvram and free_gb=40 (<55) -> calls /free once before /prompt
                    res_b = app_g["run_minimax_h3_image_inference"]({"port": 28188}, "p", 2048, 2048, 2, ref_images=ref_imgs)
                    self.assertEqual(res_b.size, (256, 256))
                    self.assertEqual(len(state["restarts"]), 1)
                    self.assertEqual(len(state["frees"]), 1)

                    # C: 1 ref with free_gb=40 -> skips /free and restart
                    res_c = app_g["run_minimax_h3_image_inference"]({"port": 28188}, "p", 2048, 2048, 3, ref_images=ref_imgs[:1])
                    self.assertEqual(res_c.size, (256, 256))
                    self.assertEqual(len(state["frees"]), 1)

                    # D: ComfyUI error status extracts concise OOM reason
                    state["error_mode"] = True
                    with self.assertRaisesRegex(RuntimeError, r"OOM @ MiniMaxH3ImageConditioning#5.*CUDA out of memory"):
                        app_g["run_minimax_h3_image_inference"]({"port": 28188}, "p", 2048, 2048, 4, ref_images=ref_imgs[:1])
            finally:
                addon._ACTIVE_JOB_CTX.req = None


if __name__ == "__main__":
    unittest.main()
