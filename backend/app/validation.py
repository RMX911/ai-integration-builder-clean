"""Deterministic static validation and safe proposed-fix generation.

No generated Python is executed, no shell commands are invoked, and no live
network or provider requests are performed.
"""

from __future__ import annotations

import ast
import re
from typing import Any

_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("OpenAI-style key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Hardcoded Bearer token", re.compile(r"Authorization[\"']?\s*[:=]\s*[\"']Bearer\s+[A-Za-z0-9._\-]{16,}[\"']")),
    ("Embedded URL credentials", re.compile(r"https?://[^/\s:@]+:[^/\s@]+@")),
]

_ENV_SECRET_KEY_RE = re.compile(r"^([A-Z0-9_]*(?:TOKEN|KEY|SECRET|PASSWORD|PASS)[A-Z0-9_]*)=(.+)$")
_PYTHON_FENCE_RE = re.compile(r"```python\s*\r?\n(.*?)```", re.DOTALL)
_BANNED_CALLS = {"eval", "exec", "compile"}
_BANNED_IMPORTS = {"subprocess", "pickle"}


def _detect_package_root(files: dict[str, str]) -> str | None:
    for path in sorted(files):
        parts = path.split("/")
        if len(parts) == 2 and parts[1] == "__init__.py":
            return parts[0]
    return None


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def _make_issue(
    *,
    check_id: str,
    rule: str,
    severity: str,
    file: str | None,
    line: int | None,
    message: str,
    why_it_matters: str,
    proposed_fix: dict[str, Any] | None = None,
) -> dict[str, Any]:
    issue_id = f"{check_id}:{file or 'package'}:{line or 0}"
    return {
        "id": issue_id,
        "check_id": check_id,
        "rule": rule,
        "severity": severity,
        "file": file,
        "line": line,
        "message": message,
        "why_it_matters": why_it_matters,
        "proposed_fix": proposed_fix,
    }


def _check_status(issues: list[dict[str, Any]]) -> str:
    if any(issue["severity"] == "error" for issue in issues):
        return "failed"
    if any(issue["severity"] == "warning" for issue in issues):
        return "warning"
    return "passed"


def _apply_replacement(files: dict[str, str], fix: dict[str, Any]) -> dict[str, str]:
    target_file = fix["file"]
    if target_file not in files:
        if fix.get("create_file"):
            updated = dict(files)
            updated[target_file] = fix["after"]
            return updated
        raise ValueError(f"Target file '{target_file}' is no longer present in this package.")
    content = files[target_file]
    before = fix["before"]
    after = fix["after"]
    if fix.get("replace_full_file"):
        updated = dict(files)
        updated[target_file] = after
        return updated
    if before not in content:
        raise ValueError("The proposed fix context no longer matches the file content.")
    updated = dict(files)
    updated[target_file] = content.replace(before, after, 1)
    return updated


def validate_package(files: dict[str, str]) -> dict[str, Any]:
    """Run deterministic static checks against a generated Python package."""
    if not isinstance(files, dict) or not files:
        raise ValueError("There are no generated files to validate.")

    sorted_paths = sorted(files)
    py_paths = [path for path in sorted_paths if path.endswith(".py")]
    pkg = _detect_package_root(files)
    parsed_trees: dict[str, ast.Module] = {}
    checks: list[dict[str, Any]] = []
    all_issues: list[dict[str, Any]] = []

    # 1. Python syntax & bytecode compilation (AST + compile(), no execution)
    syntax_issues: list[dict[str, Any]] = []
    for path in py_paths:
        try:
            tree = ast.parse(files[path], filename=path)
            compile(tree, filename=path, mode="exec", dont_inherit=True)
            parsed_trees[path] = tree
        except SyntaxError as exc:
            syntax_issues.append(
                _make_issue(
                    check_id="syntax_ast",
                    rule="Python syntax & compile",
                    severity="error",
                    file=path,
                    line=exc.lineno or 1,
                    message=f"SyntaxError: {exc.msg}.",
                    why_it_matters="Python cannot import or compile this module until the syntax error is resolved.",
                )
            )
    checks.append({
        "id": "syntax_ast",
        "category": "Code Quality & Types",
        "name": f"Python syntax & bytecode compile ({len(py_paths)} file{'s' if len(py_paths) != 1 else ''})",
        "status": _check_status(syntax_issues),
        "summary": "All Python modules parsed via AST and compiled cleanly (not executed)." if not syntax_issues else f"{len(syntax_issues)} syntax/compile error(s) found.",
        "issues": syntax_issues,
    })
    all_issues.extend(syntax_issues)

    # 2. Package structure & relative imports
    struct_issues: list[dict[str, Any]] = []
    if not pkg:
        struct_issues.append(
            _make_issue(
                check_id="package_structure",
                rule="Package structure",
                severity="error",
                file=None,
                line=None,
                message="Could not find a Python package directory containing __init__.py.",
                why_it_matters="Callers cannot import APIClient or operation wrappers without a top-level package.",
            )
        )
    else:
        required_files = [
            f"{pkg}/__init__.py",
            f"{pkg}/client.py",
            f"{pkg}/auth.py",
            f"{pkg}/config.py",
            f"{pkg}/exceptions.py",
            f"{pkg}/operations/__init__.py",
        ]
        for req in required_files:
            if req not in files:
                struct_issues.append(
                    _make_issue(
                        check_id="package_structure",
                        rule="Package structure",
                        severity="error",
                        file=req,
                        line=None,
                        message=f"Required package module '{req}' is missing.",
                        why_it_matters="Other generated modules import symbols from this file.",
                    )
                )
        for path, tree in parsed_trees.items():
            pkg_dir_parts = path.split("/")[:-1]
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level > 0:
                    up = node.level - 1
                    if up > len(pkg_dir_parts):
                        struct_issues.append(
                            _make_issue(
                                check_id="package_structure",
                                rule="Relative imports",
                                severity="error",
                                file=path,
                                line=node.lineno,
                                message="Relative import escapes the generated package root.",
                                why_it_matters="Importing this module will raise ImportError at runtime.",
                            )
                        )
                        continue
                    base_parts = pkg_dir_parts[: len(pkg_dir_parts) - up]
                    mod_parts = node.module.split(".") if node.module else []
                    target_base = "/".join(base_parts + mod_parts)
                    if not target_base:
                        continue
                    if f"{target_base}.py" not in files and f"{target_base}/__init__.py" not in files:
                        proposed_fix = None
                        if (
                            path.endswith("/operations/__init__.py")
                            and node.level == 1
                            and node.module
                            and node.module.startswith("operations.")
                        ):
                            corrected_mod = node.module[len("operations."):]
                            corrected_path = f"{'/'.join(pkg_dir_parts)}/{corrected_mod.replace('.', '/')}"
                            if f"{corrected_path}.py" in files or f"{corrected_path}/__init__.py" in files:
                                file_lines = files[path].splitlines()
                                bad_line = file_lines[node.lineno - 1] if 0 < node.lineno <= len(file_lines) else ""
                                fixed_line = bad_line.replace(f"from .{node.module} ", f"from .{corrected_mod} ", 1)
                                if bad_line and fixed_line != bad_line:
                                    proposed_fix = {
                                        "id": f"fix-ops-rel-import-{node.lineno}",
                                        "title": "Remove duplicated 'operations.' prefix in relative import",
                                        "file": path,
                                        "line_start": node.lineno,
                                        "before": bad_line,
                                        "after": fixed_line,
                                    }
                        struct_issues.append(
                            _make_issue(
                                check_id="package_structure",
                                rule="Relative imports",
                                severity="error",
                                file=path,
                                line=node.lineno,
                                message=f"Relative import target '{target_base}' does not exist in this package.",
                                why_it_matters="Importing this module will raise ModuleNotFoundError.",
                                proposed_fix=proposed_fix,
                            )
                        )
    checks.append({
        "id": "package_structure",
        "category": "Code Quality & Types",
        "name": "Package structure & imports",
        "status": _check_status(struct_issues),
        "summary": "Core package layout and relative imports resolve cleanly." if not struct_issues else f"{len(struct_issues)} structural issue(s) detected.",
        "issues": struct_issues,
    })
    all_issues.extend(struct_issues)

    # 3. Declared dependencies
    dep_issues: list[dict[str, Any]] = []
    imports_httpx = any(
        (isinstance(node, ast.Import) and any(alias.name.split(".")[0] == "httpx" for alias in node.names))
        or (isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or "").split(".")[0] == "httpx")
        for tree in parsed_trees.values()
        for node in ast.walk(tree)
    )
    req_content = files.get("requirements.txt")
    if imports_httpx:
        if req_content is None:
            dep_issues.append(
                _make_issue(
                    check_id="dependencies",
                    rule="Declared dependencies",
                    severity="warning",
                    file="requirements.txt",
                    line=1,
                    message="Package imports httpx, but requirements.txt is missing.",
                    why_it_matters="Users installing the package will not know to install httpx.",
                    proposed_fix={
                        "id": "add-requirements-httpx",
                        "title": "Add requirements.txt with httpx",
                        "file": "requirements.txt",
                        "line_start": 1,
                        "before": "(file missing)",
                        "after": "httpx>=0.27,<1.0\n",
                        "create_file": True,
                    },
                )
            )
        elif not re.search(r"^\s*httpx\b", req_content, re.MULTILINE | re.IGNORECASE):
            new_req = (req_content.rstrip("\n") + "\nhttpx>=0.27,<1.0\n").lstrip("\n")
            dep_issues.append(
                _make_issue(
                    check_id="dependencies",
                    rule="Declared dependencies",
                    severity="warning",
                    file="requirements.txt",
                    line=max(1, len(req_content.splitlines())),
                    message="Package imports httpx, but it is not declared in requirements.txt.",
                    why_it_matters="pip install -r requirements.txt will omit the HTTP client dependency.",
                    proposed_fix={
                        "id": "append-httpx-dependency",
                        "title": "Declare httpx in requirements.txt",
                        "file": "requirements.txt",
                        "line_start": 1,
                        "before": req_content,
                        "after": new_req,
                        "replace_full_file": True,
                    },
                )
            )
    checks.append({
        "id": "dependencies",
        "category": "Code Quality & Types",
        "name": "Dependencies (httpx)",
        "status": _check_status(dep_issues),
        "summary": "Required HTTP dependency declared in requirements.txt." if not dep_issues else f"{len(dep_issues)} dependency warning(s) found.",
        "issues": dep_issues,
    })
    all_issues.extend(dep_issues)

    # 4. README usage snippet check (catches real indentation bug)
    readme_issues: list[dict[str, Any]] = []
    readme = files.get("README.md")
    if readme is not None:
        for block_idx, match in enumerate(_PYTHON_FENCE_RE.finditer(readme)):
            snippet = match.group(1)
            block_start_line = _line_of(readme, match.start(1))
            try:
                ast.parse(snippet, filename="README.md")
            except SyntaxError as exc:
                err_line = block_start_line + (exc.lineno or 1) - 1
                lines = snippet.splitlines()
                idx = max(0, (exc.lineno or 1) - 1)
                bad_line = lines[idx] if idx < len(lines) else ""
                fixed_line = bad_line.lstrip(" ") if isinstance(exc, IndentationError) else None
                proposed_fix = None
                if fixed_line is not None and bad_line != fixed_line:
                    # Verify stripping leading spaces produces valid Python syntax
                    candidate_lines = list(lines)
                    candidate_lines[idx] = fixed_line
                    candidate_snippet = "\n".join(candidate_lines) + ("\n" if snippet.endswith("\n") else "")
                    try:
                        ast.parse(candidate_snippet, filename="README.md")
                        proposed_fix = {
                            "id": f"readme-dedent-{block_idx}-{err_line}",
                            "title": "Fix unexpected indentation in README usage snippet",
                            "file": "README.md",
                            "line_start": err_line,
                            "before": bad_line,
                            "after": fixed_line,
                        }
                    except SyntaxError:
                        proposed_fix = None
                readme_issues.append(
                    _make_issue(
                        check_id="readme_snippet",
                        rule="README usage snippet",
                        severity="warning",
                        file="README.md",
                        line=err_line,
                        message=f"Python example snippet has a syntax issue: {exc.msg}.",
                        why_it_matters="Copying and running the documented usage snippet directly will fail with a syntax or indentation error.",
                        proposed_fix=proposed_fix,
                    )
                )
    readme_summary = (
        "README.md was intentionally omitted in Configure."
        if readme is None
        else "All Python usage snippets in README.md parsed cleanly."
        if not readme_issues
        else f"{len(readme_issues)} snippet issue(s) found in README.md."
    )
    checks.append({
        "id": "readme_snippet",
        "category": "Code Quality & Types",
        "name": "README usage snippet",
        "status": "not_run" if readme is None else _check_status(readme_issues),
        "summary": readme_summary,
        "issues": readme_issues,
    })
    all_issues.extend(readme_issues)

    # 5. Secret & credential exposure
    secret_issues: list[dict[str, Any]] = []
    for path in sorted_paths:
        content = files[path]
        if path.endswith(".env.example"):
            for line_no, raw_line in enumerate(content.splitlines(), start=1):
                match = _ENV_SECRET_KEY_RE.match(raw_line.strip())
                if match and match.group(2).strip():
                    key = match.group(1)
                    secret_issues.append(
                        _make_issue(
                            check_id="secret_exposure",
                            rule="Secret exposure",
                            severity="error",
                            file=path,
                            line=line_no,
                            message=f"Non-empty credential placeholder detected for '{key}'.",
                            why_it_matters=".env.example is meant to be committed to source control and must never contain real credential values.",
                            proposed_fix={
                                "id": f"redact-env-{line_no}",
                                "title": f"Clear value for {key} in .env.example",
                                "file": path,
                                "line_start": line_no,
                                "before": raw_line,
                                "after": f"{key}=",
                            },
                        )
                    )
            continue
        for label, pattern in _SECRET_PATTERNS:
            for match in pattern.finditer(content):
                line_no = _line_of(content, match.start())
                secret_issues.append(
                    _make_issue(
                        check_id="secret_exposure",
                        rule="Secret exposure",
                        severity="error",
                        file=path,
                        line=line_no,
                        message=f"Possible {label} literal detected in generated file.",
                        why_it_matters="Credentials must be supplied through runtime environment variables, never embedded in generated source.",
                    )
                )
    checks.append({
        "id": "secret_exposure",
        "category": "Security, Provenance & Policy",
        "name": "Secret & credential exposure",
        "status": _check_status(secret_issues),
        "summary": "No hardcoded secrets or credential literals detected." if not secret_issues else f"{len(secret_issues)} potential credential exposure(s) found.",
        "issues": secret_issues,
    })
    all_issues.extend(secret_issues)

    # 6. Configuration & environment variables
    config_issues: list[dict[str, Any]] = []
    config_path = f"{pkg}/config.py" if pkg else "config.py"
    if config_path in files:
        config_text = files[config_path]
        if "os.getenv" not in config_text:
            config_issues.append(
                _make_issue(
                    check_id="config_env",
                    rule="Environment configuration",
                    severity="warning",
                    file=config_path,
                    line=1,
                    message="config.py does not appear to load runtime values with os.getenv.",
                    why_it_matters="Runtime configuration should be injected via environment variables.",
                )
            )
    if ".env.example" not in files:
        config_issues.append(
            _make_issue(
                check_id="config_env",
                rule="Environment configuration",
                severity="warning",
                file=".env.example",
                line=None,
                message=".env.example was omitted from this package version.",
                why_it_matters="Consumers must manually discover API_BASE_URL, API_TIMEOUT_SECONDS, and auth environment variable names.",
            )
        )
    checks.append({
        "id": "config_env",
        "category": "Security, Provenance & Policy",
        "name": "Configuration & environment variables",
        "status": _check_status(config_issues),
        "summary": "Environment-based config and .env.example template verified." if not config_issues else f"{len(config_issues)} configuration note(s) found.",
        "issues": config_issues,
    })
    all_issues.extend(config_issues)

    # 7. Operation provenance
    prov_issues: list[dict[str, Any]] = []
    op_files = [
        path for path in py_paths
        if "/operations/" in path and not path.endswith("/__init__.py")
    ]
    for path in op_files:
        if not re.search(r"^OPERATION_SOURCE\s*=\s*['\"]#/", files[path], re.MULTILINE):
            prov_issues.append(
                _make_issue(
                    check_id="operation_provenance",
                    rule="API operation provenance",
                    severity="warning",
                    file=path,
                    line=1,
                    message="Operation module is missing its OpenAPI JSON Pointer OPERATION_SOURCE.",
                    why_it_matters="Source pointers trace each generated wrapper back to the exact uploaded OpenAPI operation.",
                )
            )
    checks.append({
        "id": "operation_provenance",
        "category": "Security, Provenance & Policy",
        "name": "API operation provenance",
        "status": _check_status(prov_issues),
        "summary": f"{len(op_files)} operation module(s) retain OpenAPI source pointers." if not prov_issues else f"{len(prov_issues)} module(s) missing source pointers.",
        "issues": prov_issues,
    })
    all_issues.extend(prov_issues)

    # 8. Safe read-only execution policy
    policy_issues: list[dict[str, Any]] = []
    for path, tree in parsed_trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _BANNED_CALLS:
                policy_issues.append(
                    _make_issue(
                        check_id="execution_policy",
                        rule="Execution policy",
                        severity="error",
                        file=path,
                        line=node.lineno,
                        message=f"Disallowed dynamic execution call '{node.func.id}()' detected.",
                        why_it_matters="Generated integration packages must not execute dynamic code strings.",
                    )
                )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in _BANNED_IMPORTS:
                        policy_issues.append(
                            _make_issue(
                                check_id="execution_policy",
                                rule="Execution policy",
                                severity="error",
                                file=path,
                                line=node.lineno,
                                message=f"Disallowed module import '{top}' detected.",
                                why_it_matters="Generated API clients must not invoke subprocesses or unsafe deserialization.",
                            )
                        )
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                top = (node.module or "").split(".")[0]
                if top in _BANNED_IMPORTS:
                    policy_issues.append(
                        _make_issue(
                            check_id="execution_policy",
                            rule="Execution policy",
                            severity="error",
                            file=path,
                            line=node.lineno,
                            message=f"Disallowed module import '{top}' detected.",
                            why_it_matters="Generated API clients must not invoke subprocesses or unsafe deserialization.",
                        )
                    )
            elif path in op_files and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "request":
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    method = node.args[0].value.upper()
                    if method != "GET":
                        policy_issues.append(
                            _make_issue(
                                check_id="execution_policy",
                                rule="Read-only MVP policy",
                                severity="error",
                                file=path,
                                line=node.lineno,
                                message=f"Non-GET HTTP method '{method}' found in generated operation module.",
                                why_it_matters="This MVP restricts generated operation wrappers to read-only GET requests.",
                            )
                        )
    checks.append({
        "id": "execution_policy",
        "category": "Security, Provenance & Policy",
        "name": "Execution policy (read-only)",
        "status": _check_status(policy_issues),
        "summary": "No unsafe imports, dynamic execution, or non-GET wrappers detected." if not policy_issues else f"{len(policy_issues)} policy violation(s) detected.",
        "issues": policy_issues,
    })
    all_issues.extend(policy_issues)

    # 9. Mock HTTP integration tests (not executed in FastAPI validation API; run offline in backend unittest)
    checks.append({
        "id": "runtime_contract_tests",
        "category": "Tests",
        "name": "Mock HTTP integration tests (run offline via unittest)",
        "status": "not_run",
        "summary": "The validation API never executes generated Python. Run backend/tests/test_generated_package_validity.py locally to exercise imports and a loopback mock HTTP server.",
        "issues": [],
    })

    # 10. Real provider connectivity (ALWAYS unavailable in MVP)
    checks.append({
        "id": "real_provider_connectivity",
        "category": "Tests",
        "name": "Real provider connectivity (unavailable in MVP)",
        "status": "not_run",
        "summary": "No live provider API calls or real OAuth exchanges are performed in this MVP.",
        "issues": [],
    })

    summary = {
        "passed": sum(1 for check in checks if check["status"] == "passed"),
        "warning": sum(1 for check in checks if check["status"] == "warning"),
        "failed": sum(1 for check in checks if check["status"] == "failed"),
        "not_run": sum(1 for check in checks if check["status"] == "not_run"),
    }
    overall = "failed" if summary["failed"] else "warning" if summary["warning"] else "passed"
    return {
        "status": overall,
        "summary": summary,
        "checks": checks,
        "issues": all_issues,
    }


def apply_proposed_fix(files: dict[str, str], fix_id: str, file_path: str) -> dict[str, Any]:
    """Verify a deterministic proposed fix against current validation and apply it."""
    current = validate_package(files)
    matching_issue = next(
        (
            issue for issue in current["issues"]
            if isinstance(issue.get("proposed_fix"), dict)
            and issue["proposed_fix"].get("id") == fix_id
            and issue["proposed_fix"].get("file") == file_path
        ),
        None,
    )
    if not matching_issue:
        raise ValueError("The requested proposed fix is not currently available for this package version.")

    fix = matching_issue["proposed_fix"]
    updated_files = _apply_replacement(files, fix)
    revalidated = validate_package(updated_files)
    return {
        "files": updated_files,
        "applied_fix": {
            "id": fix["id"],
            "title": fix["title"],
            "file": fix["file"],
            "line_start": fix.get("line_start"),
            "before": fix["before"],
            "after": fix["after"],
        },
        "validation": revalidated,
    }
