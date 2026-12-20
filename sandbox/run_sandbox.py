"""Minimal Docker-based sandbox runner for isolated verification of generated packages.

Security controls:
- Preflight checks Docker CLI and daemon; returns truthful 'unavailable' result when missing.
- NEVER falls back to executing generated Python directly on the host.
- Stages package files into a clean temporary image build context (zero host bind mounts).
- Runs disposable container with:
  - --rm (automatic removal after execution)
  - --network none (network disabled)
  - --user 10001:10001 (non-root user)
  - --read-only root filesystem
  - --tmpfs /tmp:size=16m,noexec,nosuid,nodev (limited temporary writable storage)
  - --cap-drop ALL and --security-opt no-new-privileges:true
  - --cpus, --memory, --memory-swap, --pids-limit
  - Stripped host environment (no inherited API keys, tokens, or credentials)
  - Strict subprocess execution timeout with forced container removal on timeout.
"""

from __future__ import annotations

import argparse
import json
import ntpath
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any

SANDBOX_DIR = Path(__file__).resolve().parent
MAX_PACKAGE_BYTES = 16 * 1024 * 1024
MAX_PACKAGE_FILES = 2000
DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_BUILD_TIMEOUT_SECONDS = 120
DEFAULT_MEMORY_LIMIT = "256m"
DEFAULT_CPUS = "0.5"
DEFAULT_PIDS_LIMIT = 64
NON_ROOT_USER = "10001:10001"
_ALLOWED_SUBPROCESS_ENV_KEYS = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "DOCKER_HOST", "DOCKER_CONTEXT")


def _minimal_env() -> dict[str, str]:
    """Pass only minimal OS/Docker client variables — never inherit credentials or API tokens."""
    return {key: os.environ[key] for key in _ALLOWED_SUBPROCESS_ENV_KEYS if key in os.environ}


def _safe_relpath(raw_name: str) -> str:
    normalized = raw_name.replace("\\", "/")
    if (
        not normalized
        or normalized.startswith("/")
        or ntpath.splitdrive(normalized)[0]
        or "\x00" in normalized
        or any(part in {"", ".", ".."} for part in normalized.split("/"))
    ):
        raise ValueError(f"Unsafe path in generated package: {raw_name!r}")
    return normalized


def check_docker_available(timeout: float = 5.0) -> dict[str, Any]:
    """Check whether the Docker CLI is installed and the Docker daemon responds."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return {
            "available": False,
            "docker_path": None,
            "server_version": None,
            "reason": "Sandbox unavailable: Docker CLI is not installed or not on PATH.",
        }
    try:
        proc = subprocess.run(
            [docker_bin, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_minimal_env(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "available": False,
            "docker_path": docker_bin,
            "server_version": None,
            "reason": f"Sandbox unavailable: Docker daemon did not respond within {int(timeout)}s.",
        }
    except OSError as exc:
        return {
            "available": False,
            "docker_path": docker_bin,
            "server_version": None,
            "reason": f"Sandbox unavailable: Could not invoke Docker CLI ({exc}).",
        }

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        hint = detail[0] if detail else f"exit code {proc.returncode}"
        return {
            "available": False,
            "docker_path": docker_bin,
            "server_version": None,
            "reason": f"Sandbox unavailable: Docker daemon is not running or unreachable ({hint}).",
        }

    return {
        "available": True,
        "docker_path": docker_bin,
        "server_version": (proc.stdout or "").strip() or None,
        "reason": None,
    }


def stage_build_context(package_path: Path, context_dir: Path) -> int:
    """Copy Dockerfile, checker, and validated package files into a clean temporary build context."""
    pkg_dest = context_dir / "package"
    pkg_dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SANDBOX_DIR / "Dockerfile", context_dir / "Dockerfile")
    shutil.copy2(SANDBOX_DIR / "check_package.py", context_dir / "check_package.py")

    total_bytes = 0
    file_count = 0

    if package_path.is_file() and package_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(package_path, "r") as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                rel = _safe_relpath(info.filename)
                file_count += 1
                if file_count > MAX_PACKAGE_FILES:
                    raise ValueError(f"Generated package exceeds file limit ({MAX_PACKAGE_FILES}).")
                data = archive.read(info)
                total_bytes += len(data)
                if total_bytes > MAX_PACKAGE_BYTES:
                    raise ValueError("Generated package exceeds the 16 MB uncompressed limit.")
                target = pkg_dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
    elif package_path.is_dir():
        for item in sorted(package_path.rglob("*")):
            if not item.is_file():
                continue
            rel = _safe_relpath(item.relative_to(package_path).as_posix())
            file_count += 1
            if file_count > MAX_PACKAGE_FILES:
                raise ValueError(f"Generated package exceeds file limit ({MAX_PACKAGE_FILES}).")
            data = item.read_bytes()
            total_bytes += len(data)
            if total_bytes > MAX_PACKAGE_BYTES:
                raise ValueError("Generated package exceeds the 16 MB uncompressed limit.")
            target = pkg_dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    else:
        raise ValueError(f"Package path must be an existing .zip file or directory: {package_path}")

    if file_count == 0:
        raise ValueError("Generated package contains no files to verify.")
    return file_count


def build_docker_run_command(
    docker_bin: str,
    image_tag: str,
    container_name: str,
    *,
    cpus: str = DEFAULT_CPUS,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    pids_limit: int = DEFAULT_PIDS_LIMIT,
) -> list[str]:
    """Build the locked-down docker run invocation with zero host mounts or inherited credentials."""
    return [
        docker_bin,
        "run",
        "--rm",
        "--name", container_name,
        "--network", "none",
        "--user", NON_ROOT_USER,
        "--read-only",
        "--tmpfs", "/tmp:size=16m,noexec,nosuid,nodev",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges:true",
        "--cpus", str(cpus),
        "--memory", memory_limit,
        "--memory-swap", memory_limit,
        "--pids-limit", str(pids_limit),
        image_tag,
    ]


def run_in_sandbox(
    package_path: str | Path,
    *,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    build_timeout_seconds: int = DEFAULT_BUILD_TIMEOUT_SECONDS,
    cpus: str = DEFAULT_CPUS,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    pids_limit: int = DEFAULT_PIDS_LIMIT,
) -> dict[str, Any]:
    """Build and run a disposable isolated container for a generated package.

    Never executes generated Python on the host if Docker is unavailable or fails.
    """
    preflight = check_docker_available()
    if not preflight["available"]:
        return {
            "status": "unavailable",
            "executed_in_container": False,
            "live_network_call": False,
            "timed_out": False,
            "exit_code": None,
            "stdout": "",
            "stderr": "",
            "reason": preflight["reason"],
            "report": None,
        }

    docker_bin = preflight["docker_path"]
    nonce = uuid.uuid4().hex[:12]
    image_tag = f"api-builder-sandbox-{nonce}"
    container_name = f"api-builder-sandbox-run-{nonce}"
    pkg_path = Path(package_path)
    minimal_env = _minimal_env()

    with tempfile.TemporaryDirectory(prefix="api-builder-sandbox-") as tmp_dir:
        context_dir = Path(tmp_dir)
        try:
            staged_files = stage_build_context(pkg_path, context_dir)
        except ValueError as exc:
            return {
                "status": "failed",
                "executed_in_container": False,
                "live_network_call": False,
                "timed_out": False,
                "exit_code": None,
                "stdout": "",
                "stderr": str(exc),
                "reason": f"Could not stage package build context: {exc}",
                "report": None,
            }

        try:
            # 1. Build disposable image from isolated build context
            try:
                build_proc = subprocess.run(
                    [docker_bin, "build", "--no-cache", "-t", image_tag, str(context_dir)],
                    capture_output=True,
                    text=True,
                    timeout=build_timeout_seconds,
                    env=minimal_env,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                return {
                    "status": "timeout",
                    "executed_in_container": False,
                    "live_network_call": False,
                    "timed_out": True,
                    "exit_code": None,
                    "stdout": exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""),
                    "stderr": exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""),
                    "reason": f"Sandbox image build timed out after {build_timeout_seconds}s.",
                    "report": None,
                }

            if build_proc.returncode != 0:
                return {
                    "status": "failed",
                    "executed_in_container": False,
                    "live_network_call": False,
                    "timed_out": False,
                    "exit_code": build_proc.returncode,
                    "stdout": build_proc.stdout or "",
                    "stderr": build_proc.stderr or "",
                    "reason": "Sandbox image build failed.",
                    "report": None,
                }

            # 2. Run container with full isolation controls and strict timeout
            run_cmd = build_docker_run_command(
                docker_bin,
                image_tag,
                container_name,
                cpus=cpus,
                memory_limit=memory_limit,
                pids_limit=pids_limit,
            )
            try:
                run_proc = subprocess.run(
                    run_cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                    env=minimal_env,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                # Best-effort force removal of timed-out container
                subprocess.run(
                    [docker_bin, "rm", "-f", container_name],
                    capture_output=True,
                    timeout=5,
                    env=minimal_env,
                    check=False,
                )
                return {
                    "status": "timeout",
                    "executed_in_container": True,
                    "live_network_call": False,
                    "timed_out": True,
                    "exit_code": None,
                    "stdout": exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""),
                    "stderr": exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""),
                    "reason": f"Sandbox container execution timed out after {timeout_seconds}s and was removed.",
                    "staged_files": staged_files,
                    "report": None,
                }

            parsed_report: dict[str, Any] | None = None
            raw_stdout = run_proc.stdout or ""
            try:
                candidate = json.loads(raw_stdout)
                if isinstance(candidate, dict):
                    parsed_report = candidate
            except json.JSONDecodeError:
                parsed_report = None

            return {
                "status": "passed" if run_proc.returncode == 0 else "failed",
                "executed_in_container": True,
                "live_network_call": False,
                "timed_out": False,
                "exit_code": run_proc.returncode,
                "stdout": raw_stdout,
                "stderr": run_proc.stderr or "",
                "reason": None if run_proc.returncode == 0 else f"Container exited with code {run_proc.returncode}.",
                "staged_files": staged_files,
                "report": parsed_report,
            }
        finally:
            # Always clean up the disposable image
            subprocess.run(
                [docker_bin, "rmi", "-f", image_tag],
                capture_output=True,
                timeout=10,
                env=minimal_env,
                check=False,
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run offline verification of a generated package in a disposable Docker sandbox.")
    parser.add_argument("package", help="Path to a generated .zip archive or package directory.")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS, help="Container run timeout in seconds.")
    parser.add_argument("--memory", default=DEFAULT_MEMORY_LIMIT, help="Container memory limit (e.g. 256m).")
    parser.add_argument("--cpus", default=DEFAULT_CPUS, help="Container CPU limit (e.g. 0.5).")
    parser.add_argument("--pids-limit", type=int, default=DEFAULT_PIDS_LIMIT, help="Maximum container PIDs.")
    args = parser.parse_args(argv)

    result = run_in_sandbox(
        args.package,
        timeout_seconds=args.timeout,
        memory_limit=args.memory,
        cpus=args.cpus,
        pids_limit=args.pids_limit,
    )
    print(json.dumps(result, indent=2))
    if result["status"] == "passed":
        return 0
    if result["status"] == "unavailable":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
