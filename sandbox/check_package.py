"""Offline compile, import, and loopback mock-HTTP verification executed INSIDE the sandbox container.

Never contacts external hosts or real provider APIs.
"""

from __future__ import annotations

import importlib
import inspect
import json
import os
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, get_args, get_origin

PACKAGE_ROOT = Path("/app/package")


class _LoopbackMockHandler(BaseHTTPRequestHandler):
    recorded: list[dict[str, Any]] = []

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        self.__class__.recorded.append({"path": self.path, "headers": dict(self.headers.items())})
        if "__sandbox_404__" in self.path:
            raw = b'{"error":"not_found"}'
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        raw = json.dumps({"ok": True, "path": self.path, "_simulated": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def _find_package_name(root: Path) -> str:
    for child in sorted(root.iterdir()):
        if child.is_dir() and (child / "__init__.py").is_file():
            return child.name
    raise RuntimeError("No generated Python package directory containing __init__.py was found.")


def _sample_arg_for(param: inspect.Parameter) -> Any:
    ann = param.annotation
    if ann is int:
        return 1
    if ann is float:
        return 1.0
    if ann is bool:
        return True
    if ann is str:
        return "sample"
    origin = get_origin(ann)
    if origin is types.UnionType or origin is not None:
        args = get_args(ann)
        if int in args:
            return 1
        if float in args:
            return 1.0
        if bool in args:
            return True
    return "sample"


def main() -> int:
    result: dict[str, Any] = {
        "executed_in_container": True,
        "live_network_call": False,
        "uid": os.getuid() if hasattr(os, "getuid") else None,
        "compile_ok": False,
        "import_ok": False,
        "operations_tested": [],
        "error_handling_ok": False,
        "errors": [],
    }

    if not PACKAGE_ROOT.is_dir():
        result["errors"].append("Staged package directory /app/package is missing.")
        print(json.dumps(result, indent=2))
        return 1

    # 1. Bytecode compile check (no .pyc written)
    py_files = sorted(PACKAGE_ROOT.rglob("*.py"))
    for py_file in py_files:
        try:
            source = py_file.read_text(encoding="utf-8")
            compile(source, filename=str(py_file.relative_to(PACKAGE_ROOT)), mode="exec", dont_inherit=True)
        except Exception as exc:
            result["errors"].append(f"Compile error in {py_file.name}: {exc}")
    if result["errors"]:
        print(json.dumps(result, indent=2))
        return 1
    result["compile_ok"] = True
    result["compiled_files"] = len(py_files)

    # 2. Real import check
    try:
        pkg_name = _find_package_name(PACKAGE_ROOT)
        result["package_name"] = pkg_name
        sys.path.insert(0, str(PACKAGE_ROOT))
        pkg = importlib.import_module(pkg_name)
        ops = importlib.import_module(f"{pkg_name}.operations")
        exc_mod = importlib.import_module(f"{pkg_name}.exceptions")
        importlib.import_module(f"{pkg_name}.config")
        importlib.import_module(f"{pkg_name}.auth")
        importlib.import_module(f"{pkg_name}.client")
    except Exception as exc:
        result["errors"].append(f"Import error: {type(exc).__name__}: {exc}")
        print(json.dumps(result, indent=2))
        return 1
    result["import_ok"] = True

    # 3. Controlled in-container loopback mock HTTP test (works with --network none)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LoopbackMockHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{port}"
        with pkg.APIClient(base_url=base_url, timeout=5.0) as client:
            for name, obj in sorted(vars(ops).items()):
                if not callable(obj) or name.startswith("_") or getattr(obj, "__module__", "") == pkg.APIClient.__module__:
                    continue
                sig = inspect.signature(obj)
                args: list[Any] = [client]
                kwargs: dict[str, Any] = {}
                for p_name, param in list(sig.parameters.items())[1:]:
                    if param.default is not inspect.Parameter.empty:
                        continue
                    if param.kind == inspect.Parameter.KEYWORD_ONLY:
                        kwargs[p_name] = _sample_arg_for(param)
                    else:
                        args.append(_sample_arg_for(param))
                try:
                    obj(*args, **kwargs)
                    result["operations_tested"].append({"name": name, "status": "passed"})
                except exc_mod.MissingCredentialsError:
                    # Expected when auth env vars are intentionally withheld in sandbox
                    result["operations_tested"].append({"name": name, "status": "skipped_missing_credentials"})
                except Exception as exc:
                    result["operations_tested"].append({"name": name, "status": "failed", "error": f"{type(exc).__name__}: {exc}"})
                    result["errors"].append(f"Operation '{name}' failed: {type(exc).__name__}: {exc}")

            # Verify HTTP 404 raises IntegrationAPIError with status_code == 404
            try:
                client.request("GET", "/__sandbox_404__", params={}, headers={}, response_kind="json")
                result["errors"].append("Expected IntegrationAPIError on mock HTTP 404.")
            except exc_mod.IntegrationAPIError as api_err:
                if api_err.status_code == 404:
                    result["error_handling_ok"] = True
                else:
                    result["errors"].append(f"Unexpected status_code on mock 404: {api_err.status_code}")
    finally:
        server.shutdown()
        server.server_close()

    status_ok = result["compile_ok"] and result["import_ok"] and result["error_handling_ok"] and not result["errors"]
    result["status"] = "passed" if status_ok else "failed"
    print(json.dumps(result, indent=2))
    return 0 if status_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
