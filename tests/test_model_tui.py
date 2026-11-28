"""Public-seam unit tests for model-tui."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import model_tui


def _probe_script_cmd(payload: dict) -> list[str]:
    code = f"import json; print(json.dumps({payload!r}))"
    return [sys.executable, "-c", code]


class ModelTuiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.cfg_path = self.tmp_dir / "model-tui.json"
        self.route_cache = self.tmp_dir / "route-cache.json"
        self.cc_cache = self.tmp_dir / "cc-cooldown.json"
        self.cc_projects = self.tmp_dir / "claude-projects"
        self.cc_projects.mkdir()
        self._env_patch = unittest.mock.patch.dict(
            os.environ,
            {
                "MODEL_TUI_CONFIG": str(self.cfg_path),
                "MODEL_TUI_ROUTE_CACHE": str(self.route_cache),
                "MODEL_TUI_CC_COOLDOWN_CACHE": str(self.cc_cache),
                "CLAUDE_PROJECTS_DIR": str(self.cc_projects),
                "CLAUDE_CREDENTIALS_PATH": str(self.tmp_dir / "missing-creds.json"),
                "CLAUDE_USAGE_JSON": "",
                "MODEL_TUI_ROUTE_TTL_SEC": "300",
            },
            clear=False,
        )
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        self._tmp.cleanup()

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = model_tui.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_builtin_claude_single_channel_and_oauth_usage(self) -> None:
        usage = {
            "five_hour": {"utilization": 25, "resets_at": "2026-11-27T15:00:00Z"},
            "seven_day": {"utilization": 40, "resets_at": "2026-12-01T00:00:00Z"},
        }
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_USAGE_JSON": json.dumps(usage)}):
            rc, out, _ = self._run_cli(["--model", "opus-high", "--check"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["model"], "opus")
        self.assertEqual(data["effort"], "high")
        self.assertEqual(data["backend"], "claude")
        self.assertTrue(data["available"])
        self.assertAlmostEqual(data["remaining"], 0.60, places=2)
        self.assertEqual(data["cmd"], ["claude", "--model", "opus", "--effort", "high"])

    def test_two_channel_probe_cmd_picks_earlier_weekly_reset(self) -> None:
        now_ts = model_tui._parse_iso_ts("2026-11-27T10:00:00Z")
        assert now_ts is not None
        cfg = {
            "models": {
                "opus": {
                    "aliases": ["claude-opus"],
                    "channels": [
                        {
                            "backend": "sub-later",
                            "cmd": ["sub-later", "--model", "{model}", "--effort", "{effort}"],
                            "probe_cmd": _probe_script_cmd(
                                {
                                    "remaining": 0.80,
                                    "five_hour_reset": "2026-11-27T14:00:00Z",
                                    "weekly_reset": "2026-12-04T00:00:00Z",
                                    "available": True,
                                }
                            ),
                        },
                        {
                            "backend": "sub-earlier",
                            "cmd": ["sub-earlier", "--model", "{model}", "--effort", "{effort}"],
                            "probe_cmd": _probe_script_cmd(
                                {
                                    "remaining": 0.55,
                                    "five_hour_reset": "2026-11-27T15:00:00Z",
                                    "weekly_reset": "2026-11-29T00:00:00Z",
                                    "available": True,
                                }
                            ),
                        },
                    ],
                }
            }
        }
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

        sel = model_tui.select_backend_details(model="opus", effort="medium", now_ts=now_ts)
        self.assertEqual(sel["backend"], "sub-earlier")
        self.assertEqual(sel["reason"], "earlier_weekly_reset")
        self.assertTrue(sel["available"])
        self.assertFalse(sel["route_cached"])

    def test_two_channel_probe_cmd_tiebreaks_on_five_hour_reset(self) -> None:
        now_ts = model_tui._parse_iso_ts("2026-11-27T10:00:00Z")
        assert now_ts is not None
        cfg = {
            "models": {
                "opus": {
                    "channels": [
                        {
                            "backend": "sub-a",
                            "cmd": ["sub-a", "--model", "{model}"],
                            "probe_cmd": _probe_script_cmd(
                                {
                                    "remaining": 0.70,
                                    "five_hour_reset": "2026-11-27T14:30:00Z",
                                    "weekly_reset": "2026-12-01T00:00:00Z",
                                    "available": True,
                                }
                            ),
                        },
                        {
                            "backend": "sub-b",
                            "cmd": ["sub-b", "--model", "{model}"],
                            "probe_cmd": _probe_script_cmd(
                                {
                                    "remaining": 0.70,
                                    "five_hour_reset": "2026-11-27T12:00:00Z",
                                    "weekly_reset": "2026-12-01T00:00:20Z",
                                    "available": True,
                                }
                            ),
                        },
                    ]
                }
            }
        }
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

        sel = model_tui.select_backend_details(model="opus", now_ts=now_ts)
        self.assertEqual(sel["backend"], "sub-b")
        self.assertEqual(sel["reason"], "earlier_5h_reset")

    def test_exhausted_channel_failover(self) -> None:
        now_ts = model_tui._parse_iso_ts("2026-11-27T10:00:00Z")
        assert now_ts is not None
        cfg = {
            "models": {
                "opus": {
                    "channels": [
                        {
                            "backend": "primary",
                            "cmd": ["primary", "--model", "{model}"],
                            "probe_cmd": _probe_script_cmd(
                                {
                                    "remaining": 0.0,
                                    "five_hour_reset": "2026-11-27T12:00:00Z",
                                    "weekly_reset": "2026-11-28T00:00:00Z",
                                    "available": False,
                                }
                            ),
                        },
                        {
                            "backend": "backup",
                            "cmd": ["backup", "--model", "{model}"],
                            "probe_cmd": _probe_script_cmd(
                                {
                                    "remaining": 0.45,
                                    "five_hour_reset": "2026-11-27T14:00:00Z",
                                    "weekly_reset": "2026-12-03T00:00:00Z",
                                    "available": True,
                                }
                            ),
                        },
                    ]
                }
            }
        }
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

        sel = model_tui.select_backend_details(model="opus", now_ts=now_ts)
        self.assertEqual(sel["backend"], "backup")
        self.assertEqual(sel["reason"], "failover_only_available")
        self.assertTrue(sel["available"])

    def test_route_cache_ttl_and_cache_only_and_no_cache(self) -> None:
        now_ts = model_tui._parse_iso_ts("2026-11-27T10:00:00Z")
        assert now_ts is not None
        cfg = {
            "models": {
                "opus": {
                    "channels": [
                        {
                            "backend": "alpha",
                            "cmd": ["alpha", "--model", "{model}"],
                            "probe_cmd": _probe_script_cmd(
                                {
                                    "remaining": 0.80,
                                    "five_hour_reset": "2026-11-27T14:00:00Z",
                                    "weekly_reset": "2026-12-02T00:00:00Z",
                                    "available": True,
                                }
                            ),
                        },
                        {
                            "backend": "beta",
                            "cmd": ["beta", "--model", "{model}"],
                            "probe_cmd": _probe_script_cmd(
                                {
                                    "remaining": 0.60,
                                    "five_hour_reset": "2026-11-27T13:00:00Z",
                                    "weekly_reset": "2026-11-29T00:00:00Z",
                                    "available": True,
                                }
                            ),
                        },
                    ]
                }
            }
        }
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

        # Cache miss before first probe
        miss = model_tui.select_backend_details(model="opus", now_ts=now_ts, cache_only=True)
        self.assertEqual(miss["backend"], "unknown")
        self.assertEqual(miss["reason"], "cache_miss")

        # Live probe populates route cache
        first = model_tui.select_backend_details(model="opus", now_ts=now_ts)
        self.assertEqual(first["backend"], "beta")
        self.assertFalse(first["route_cached"])

        # Within TTL -> cache hit without probing
        cached = model_tui.select_backend_details(model="opus", now_ts=now_ts + 60, cache_only=True)
        self.assertEqual(cached["backend"], "beta")
        self.assertTrue(cached["route_cached"])

        # Past TTL -> cache miss
        expired = model_tui.select_backend_details(model="opus", now_ts=now_ts + 301, cache_only=True)
        self.assertEqual(expired["backend"], "unknown")
        self.assertEqual(expired["reason"], "cache_miss")

        # --no-cache bypasses cache
        bypassed = model_tui.select_backend_details(model="opus", now_ts=now_ts + 60, use_cache=False)
        self.assertEqual(bypassed["backend"], "beta")
        self.assertFalse(bypassed["route_cached"])

    def test_adhoc_provider_model_syntax(self) -> None:
        rc, out, _ = self._run_cli(["--model", "codex:o3", "--check"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["model"], "codex:o3")
        self.assertEqual(data["backend"], "codex")
        self.assertEqual(data["cmd"], ["codex", "--model", "o3"])

    def test_list_models_outputs_registry_json(self) -> None:
        rc, out, _ = self._run_cli(["--list-models"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertIn("opus", data)
        self.assertIn("sonnet", data)
        self.assertEqual(data["opus"]["channels"][0]["backend"], "claude")

    def test_forbidden_print_flags_rejected(self) -> None:
        for flag in ("-p", "--print", "--output-format=json", "-vp"):
            rc, _out, err = self._run_cli(["--model", "opus", flag, "hello"])
            self.assertEqual(rc, 2, f"Expected exit 2 for {flag}")
            self.assertIn("forbidden", err.lower())

    def test_probe_cc_usage_refreshes_expired_and_401_oauth_token_once(self) -> None:
        import http.server
        import threading
        import time

        state: dict[str, object] = {"auth_headers": [], "valid_token": "fresh-tok"}

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                auth = self.headers.get("Authorization", "")
                cast_headers = state["auth_headers"]
                assert isinstance(cast_headers, list)
                cast_headers.append(auth)
                if auth == f"Bearer {state['valid_token']}":
                    body = json.dumps(
                        {
                            "seven_day": {"utilization": 60.0, "resets_at": "2026-11-30T05:00:00Z"},
                            "five_hour": {"utilization": 10.0, "resets_at": "2026-11-29T02:00:00Z"},
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    body = b'{"type":"error","error":{"type":"authentication_error","message":"OAuth access token has expired."}}'
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            creds = self.tmp_dir / ".credentials.json"
            refresh_log = self.tmp_dir / "refresh.log"
            fake_claude = self.tmp_dir / "fake-claude"
            fake_claude.write_text(
                f"#!{sys.executable}\n"
                "import json, os, sys, time\n"
                f"log = {str(refresh_log)!r}\n"
                f"creds = {str(creds)!r}\n"
                "with open(log, 'a', encoding='utf-8') as f:\n"
                "    f.write(' '.join(sys.argv[1:]) + '\\n')\n"
                "if sys.argv[1:3] == ['auth', 'status']:\n"
                "    new_tok = os.environ.get('TEST_NEW_TOK', 'fresh-tok')\n"
                "    payload = {'claudeAiOauth': {'accessToken': new_tok, 'expiresAt': int((time.time() + 3600) * 1000)}}\n"
                "    with open(creds, 'w', encoding='utf-8') as f:\n"
                "        json.dump(payload, f)\n"
                "    sys.exit(0)\n"
                "sys.exit(1)\n",
                encoding="utf-8",
            )
            fake_claude.chmod(0o755)

            with unittest.mock.patch.dict(os.environ, {"CLAUDE_CREDENTIALS_PATH": str(creds), "CLAUDE_USAGE_JSON": ""}):
                # Case 1: Proactively refreshes when expiresAt is in the past
                creds.write_text(
                    json.dumps({"claudeAiOauth": {"accessToken": "stale-tok", "expiresAt": 1000}}),
                    encoding="utf-8",
                )
                res1 = model_tui.probe_cc_usage(
                    usage_url=f"http://127.0.0.1:{port}/usage",
                    timeout_sec=3.0,
                    claude_bin=str(fake_claude),
                )
                self.assertIsNotNone(res1)
                assert res1 is not None
                self.assertAlmostEqual(res1["min_remaining"], 0.4, places=3)
                self.assertEqual(res1["weekly_reset_iso"], "2026-11-30T05:00:00Z")
                self.assertEqual(refresh_log.read_text(encoding="utf-8").splitlines(), ["auth status"])
                self.assertEqual(state["auth_headers"], ["Bearer fresh-tok"])

                # Case 2: Refreshes once on HTTP 401 even if expiresAt looked valid
                state["auth_headers"] = []
                refresh_log.unlink()
                creds.write_text(
                    json.dumps({"claudeAiOauth": {"accessToken": "revoked-tok", "expiresAt": int((time.time() + 7200) * 1000)}}),
                    encoding="utf-8",
                )
                res2 = model_tui.probe_cc_usage(
                    usage_url=f"http://127.0.0.1:{port}/usage",
                    timeout_sec=3.0,
                    claude_bin=str(fake_claude),
                )
                self.assertIsNotNone(res2)
                assert res2 is not None
                self.assertAlmostEqual(res2["min_remaining"], 0.4, places=3)
                self.assertEqual(refresh_log.read_text(encoding="utf-8").splitlines(), ["auth status"])
                self.assertEqual(state["auth_headers"], ["Bearer revoked-tok", "Bearer fresh-tok"])

                # Case 3: Persistent 401 after refresh does not loop (at most 1 refresh attempt)
                state["auth_headers"] = []
                refresh_log.unlink()
                with unittest.mock.patch.dict(os.environ, {"TEST_NEW_TOK": "still-bad-tok"}):
                    creds.write_text(
                        json.dumps({"claudeAiOauth": {"accessToken": "bad-tok", "expiresAt": int((time.time() + 7200) * 1000)}}),
                        encoding="utf-8",
                    )
                    res3 = model_tui.probe_cc_usage(
                        usage_url=f"http://127.0.0.1:{port}/usage",
                        timeout_sec=3.0,
                        claude_bin=str(fake_claude),
                    )
                self.assertIsNone(res3)
                self.assertEqual(refresh_log.read_text(encoding="utf-8").splitlines(), ["auth status"])
                self.assertEqual(state["auth_headers"], ["Bearer bad-tok", "Bearer still-bad-tok"])
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2.0)

    def test_probe_cc_usage_caps_http_timeout_separately_from_refresh_timeout(self) -> None:
        creds = self.tmp_dir / ".credentials.json"
        creds.write_text(
            json.dumps({"claudeAiOauth": {"accessToken": "stale-tok", "expiresAt": 1000}}),
            encoding="utf-8",
        )
        seen_refresh_timeouts: list[float] = []
        seen_http_timeouts: list[float] = []

        def fake_run(cmd: list[str], **kwargs: object) -> unittest.mock.Mock:
            seen_refresh_timeouts.append(float(kwargs["timeout"]))  # type: ignore[arg-type]
            creds.write_text(
                json.dumps({"claudeAiOauth": {"accessToken": "fresh-tok", "expiresAt": 9_999_999_999_000}}),
                encoding="utf-8",
            )
            return unittest.mock.Mock(returncode=0)

        class _FakeResp:
            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def read(self) -> bytes:
                return json.dumps(
                    {
                        "seven_day": {"utilization": 20.0, "resets_at": "2026-12-01T00:00:00Z"},
                        "five_hour": {"utilization": 10.0, "resets_at": "2026-11-29T02:00:00Z"},
                    }
                ).encode("utf-8")

        def fake_urlopen(req: object, timeout: float = 0.0) -> _FakeResp:
            seen_http_timeouts.append(float(timeout))
            return _FakeResp()

        with (
            unittest.mock.patch.dict(os.environ, {"CLAUDE_CREDENTIALS_PATH": str(creds), "CLAUDE_USAGE_JSON": ""}),
            unittest.mock.patch.object(model_tui.subprocess, "run", side_effect=fake_run),
            unittest.mock.patch.object(model_tui.urllib.request, "urlopen", side_effect=fake_urlopen),
        ):
            res = model_tui.probe_channel(
                {"backend": "claude", "cmd": ["claude"]},
                timeout_sec=10,
                claude_bin="fake-claude",
            )
        self.assertEqual(res["probe_status"], "ok")
        self.assertEqual(seen_refresh_timeouts, [model_tui.CC_AUTH_REFRESH_TIMEOUT_SEC])
        self.assertEqual(seen_http_timeouts, [model_tui.CC_USAGE_TIMEOUT_SEC])

    def test_cc_probe_failed_visibility(self) -> None:
        # Single-channel CLI --check surfaces cc_probe_failed when Claude OAuth probe fails
        rc, out, _ = self._run_cli(["--model", "opus", "--check"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["available"])
        self.assertEqual(data["channels"]["claude"]["probe_status"], "no_usage_data")
        self.assertTrue(data.get("cc_probe_failed"))

        # Valid usage clears cc_probe_failed
        usage = {
            "five_hour": {"utilization": 25, "resets_at": "2026-11-27T15:00:00Z"},
            "seven_day": {"utilization": 40, "resets_at": "2026-12-01T00:00:00Z"},
        }
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_USAGE_JSON": json.dumps(usage)}):
            rc_ok, out_ok, _ = self._run_cli(["--model", "opus", "--check"])
        self.assertEqual(rc_ok, 0)
        self.assertNotIn("cc_probe_failed", json.loads(out_ok))

        # Multi-channel live probe + cache hit preserve cc_probe_failed when Claude probe fails
        now_ts = model_tui._parse_iso_ts("2026-11-27T10:00:00Z")
        assert now_ts is not None
        cfg = {
            "models": {
                "opus": {
                    "channels": [
                        {"backend": "claude", "cmd": ["claude", "--model", "{model}"]},
                        {
                            "backend": "backup",
                            "cmd": ["backup", "--model", "{model}"],
                            "probe_cmd": _probe_script_cmd(
                                {
                                    "remaining": 0.70,
                                    "five_hour_reset": "2026-11-27T14:00:00Z",
                                    "weekly_reset": "2026-12-01T00:00:00Z",
                                    "available": True,
                                }
                            ),
                        },
                    ]
                }
            }
        }
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

        live = model_tui.select_backend_details(model="opus", now_ts=now_ts)
        self.assertTrue(live.get("cc_probe_failed"))
        self.assertEqual(live["channels"]["claude"]["probe_status"], "no_usage_data")

        cached = model_tui.select_backend_details(model="opus", now_ts=now_ts + 30, cache_only=True)
        self.assertTrue(cached["route_cached"])
        self.assertTrue(cached.get("cc_probe_failed"))


if __name__ == "__main__":
    unittest.main()
