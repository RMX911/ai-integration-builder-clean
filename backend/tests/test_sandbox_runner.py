"""Mocked unit tests for sandbox/run_sandbox.py control flow and security flags.

IMPORTANT: These tests mock subprocess/shutil calls to verify preflight handling,
Docker command construction, build-context staging safety, timeout cleanup, and
no-host-fallback behavior. They do NOT verify actual Docker container execution or
kernel-level isolation (which require a Docker-enabled host).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
SANDBOX_DIR = REPO_ROOT / "sandbox"
if str(SANDBOX_DIR) not in sys.path:
    sys.path.insert(0, str(SANDBOX_DIR))

import run_sandbox  # noqa: E402

PETSTORE_ZIP = REPO_ROOT / "testData" / "petstore-verified-v1.zip"


class SandboxRunnerMockTests(unittest.TestCase):
    def test_preflight_unavailable_when_docker_missing(self) -> None:
        with patch.object(run_sandbox.shutil, "which", return_value=None):
            status = run_sandbox.check_docker_available()
            self.assertFalse(status["available"])
            self.assertIn("Sandbox unavailable", status["reason"])

            result = run_sandbox.run_in_sandbox(PETSTORE_ZIP)
            self.assertEqual(result["status"], "unavailable")
            self.assertFalse(result["executed_in_container"])
            self.assertIn("Sandbox unavailable", result["reason"])

    def test_preflight_unavailable_when_daemon_down_or_times_out(self) -> None:
        with patch.object(run_sandbox.shutil, "which", return_value="docker"):
            down = subprocess.CompletedProcess(["docker", "info"], 1, "", "Cannot connect to the Docker daemon")
            with patch.object(run_sandbox.subprocess, "run", return_value=down):
                status = run_sandbox.check_docker_available()
                self.assertFalse(status["available"])
                self.assertIn("not running", status["reason"])

            with patch.object(run_sandbox.subprocess, "run", side_effect=subprocess.TimeoutExpired(["docker", "info"], 5)):
                status = run_sandbox.check_docker_available()
                self.assertFalse(status["available"])
                self.assertIn("did not respond", status["reason"])

    def test_no_host_execution_fallback_when_unavailable(self) -> None:
        with patch.object(run_sandbox.shutil, "which", return_value=None), patch.object(
            run_sandbox.subprocess, "run"
        ) as mocked_run:
            result = run_sandbox.run_in_sandbox(PETSTORE_ZIP)
            self.assertEqual(result["status"], "unavailable")
            mocked_run.assert_not_called()

    def test_stage_build_context_accepts_petstore_zip_and_rejects_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = Path(tmp) / "ctx"
            count = run_sandbox.stage_build_context(PETSTORE_ZIP, ctx)
            self.assertGreaterEqual(count, 10)
            self.assertTrue((ctx / "Dockerfile").is_file())
            self.assertTrue((ctx / "check_package.py").is_file())
            self.assertTrue((ctx / "package" / "integration" / "client.py").is_file())

        for bad_name in ("../escape.py", "/etc/passwd", "C:/windows/evil.py", "a/../../b.py"):
            with self.subTest(bad_name=bad_name), tempfile.TemporaryDirectory() as tmp:
                bad_zip = Path(tmp) / "bad.zip"
                with zipfile.ZipFile(bad_zip, "w") as zf:
                    zf.writestr(bad_name, "print('bad')")
                with self.assertRaises(ValueError):
                    run_sandbox.stage_build_context(bad_zip, Path(tmp) / "ctx")

    def test_docker_run_command_enforces_all_isolation_controls(self) -> None:
        cmd = run_sandbox.build_docker_run_command(
            "docker",
            "api-builder-sandbox-abc",
            "api-builder-sandbox-run-abc",
            cpus="0.5",
            memory_limit="256m",
            pids_limit=64,
        )
        self.assertIn("--rm", cmd)
        self.assertIn("--network", cmd)
        self.assertEqual(cmd[cmd.index("--network") + 1], "none")
        self.assertEqual(cmd[cmd.index("--user") + 1], "10001:10001")
        self.assertIn("--read-only", cmd)
        self.assertIn("--tmpfs", cmd)
        self.assertIn("noexec", cmd[cmd.index("--tmpfs") + 1])
        self.assertEqual(cmd[cmd.index("--cap-drop") + 1], "ALL")
        self.assertEqual(cmd[cmd.index("--security-opt") + 1], "no-new-privileges:true")
        self.assertEqual(cmd[cmd.index("--cpus") + 1], "0.5")
        self.assertEqual(cmd[cmd.index("--memory") + 1], "256m")
        self.assertEqual(cmd[cmd.index("--memory-swap") + 1], "256m")
        self.assertEqual(cmd[cmd.index("--pids-limit") + 1], "64")
        # Strictly no host mounts or forwarded env vars
        for forbidden in ("-v", "--volume", "--mount", "-e", "--env", "--env-file"):
            self.assertNotIn(forbidden, cmd)

    def test_minimal_env_strips_secrets_and_credentials(self) -> None:
        with patch.dict("os.environ", {"MY_SECRET_TOKEN": "super-secret", "API_KEY_API_KEY": "live-key", "PATH": "/usr/bin"}):
            env = run_sandbox._minimal_env()
            self.assertNotIn("MY_SECRET_TOKEN", env)
            self.assertNotIn("API_KEY_API_KEY", env)
            self.assertEqual(env.get("PATH"), "/usr/bin")

    def test_mocked_timeout_forces_container_and_image_removal(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[1] == "info":
                return subprocess.CompletedProcess(cmd, 0, "27.0.0\n", "")
            if cmd[1] == "build":
                return subprocess.CompletedProcess(cmd, 0, "Built\n", "")
            if cmd[1] == "run":
                raise subprocess.TimeoutExpired(cmd, 15, output="partial out", stderr="partial err")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with patch.object(run_sandbox.shutil, "which", return_value="docker"), patch.object(
            run_sandbox.subprocess, "run", side_effect=fake_run
        ):
            result = run_sandbox.run_in_sandbox(PETSTORE_ZIP, timeout_seconds=15)

        self.assertEqual(result["status"], "timeout")
        self.assertTrue(result["timed_out"])
        self.assertEqual(result["stdout"], "partial out")
        self.assertEqual(result["stderr"], "partial err")
        self.assertTrue(any(c[:3] == ["docker", "rm", "-f"] for c in calls))
        self.assertTrue(any(c[:3] == ["docker", "rmi", "-f"] for c in calls))

    def test_mocked_success_and_nonzero_exit_parse_and_cleanup(self) -> None:
        calls: list[list[str]] = []
        payload = json.dumps({"status": "passed", "executed_in_container": True, "live_network_call": False})

        def fake_ok(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[1] == "info":
                return subprocess.CompletedProcess(cmd, 0, "27.0.0\n", "")
            if cmd[1] == "build":
                return subprocess.CompletedProcess(cmd, 0, "ok", "")
            if cmd[1] == "run":
                return subprocess.CompletedProcess(cmd, 0, payload, "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with patch.object(run_sandbox.shutil, "which", return_value="docker"), patch.object(
            run_sandbox.subprocess, "run", side_effect=fake_ok
        ):
            res = run_sandbox.run_in_sandbox(PETSTORE_ZIP)
        self.assertEqual(res["status"], "passed")
        self.assertEqual(res["exit_code"], 0)
        self.assertTrue(res["report"]["executed_in_container"])
        self.assertTrue(any(c[:3] == ["docker", "rmi", "-f"] for c in calls))

        def fake_fail(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            if cmd[1] == "info":
                return subprocess.CompletedProcess(cmd, 0, "27.0.0\n", "")
            if cmd[1] == "build":
                return subprocess.CompletedProcess(cmd, 0, "ok", "")
            if cmd[1] == "run":
                return subprocess.CompletedProcess(cmd, 1, "", "ImportError: boom")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with patch.object(run_sandbox.shutil, "which", return_value="docker"), patch.object(
            run_sandbox.subprocess, "run", side_effect=fake_fail
        ):
            fail_res = run_sandbox.run_in_sandbox(PETSTORE_ZIP)
        self.assertEqual(fail_res["status"], "failed")
        self.assertEqual(fail_res["exit_code"], 1)
        self.assertIn("ImportError", fail_res["stderr"])


if __name__ == "__main__":
    unittest.main()
