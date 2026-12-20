# API Integration Builder

A local, browser-based API integration builder implementing OpenAPI/Swagger file upload and SSRF-safe direct URL ingestion, operation discovery/filtering/selection, Gemini-assisted custom requirement interpretation (with deterministic fallback), deterministic Python package generation, static validation and explicit proposed-fix remediation, offline fixture-based mock testing, local processing status, ZIP download, and an optional Docker-based sandbox runner.

Live provider API calls, OAuth token exchanges, background job queues, and multi-language output are **not** part of this MVP. Python code generation remains 100% deterministic; Gemini is used solely to map natural-language requirements to the parsed OpenAPI catalogue as validated JSON.

## Requirements

- Node.js 20.9 or newer and npm.
- Python 3.11 or newer (Python 3.14 is supported by the declared dependencies).
- *(Optional, for isolated sandbox execution only)* Docker Desktop / Docker Engine.
- Windows PowerShell commands are shown below. Use `npm.cmd` if PowerShell blocks `npm.ps1`.

## Setup

From the repository root, create the Python environment and install backend dependencies:

```powershell
python -m venv backend\.venv
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

Install frontend dependencies and copy the environment example:

```powershell
cd frontend
npm.cmd install
Copy-Item ..\.env.example .env.local
cd ..
```

`BACKEND_API_BASE_URL` is read server-side by the Next.js proxy and defaults to `http://127.0.0.1:8000`. Keep API secrets out of `NEXT_PUBLIC_*` variables. FastAPI's `CORS_ORIGINS` defaults to localhost frontend origins; normal browser requests use the same-origin Next.js proxy.

To enable live Gemini-assisted requirement interpretation, set `GEMINI_API_KEY` and optionally `GEMINI_MODEL` (default `gemini-3.5-flash-lite`) in `backend/.env` (excluded from Git via `.gitignore`). When `GEMINI_API_KEY` is omitted, unavailable, rate-limited, or returns invalid JSON, the backend falls back automatically to deterministic requirement matching and reports the active interpreter truthfully in the UI and generated `README.md`.

## Run locally

In one PowerShell window from the repository root:

```powershell
.\backend\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --reload --host 127.0.0.1 --port 8000
```

In a second window:

```powershell
cd frontend
npm.cmd run dev
```

Open `http://localhost:3000`. FastAPI health and interactive docs are available at `http://127.0.0.1:8000/health` and `/docs`.

## Implemented Workflows

- **Specification ingestion:** Upload UTF-8 `.json`, `.yaml`, or `.yml` files (max 2 MB) or ingest a direct public `http://`/`https://` OpenAPI document URL (SSRF-protected, ports `80`/`443`, redirect re-validation, HTML webpage rejection, 10s timeout, 2 MB cap). External `$ref` files are rejected.
- **Discovery, configuration & generation:** Filter/group documented operations, select read-only `GET` operations, set additive options (`include_readme`, `include_env_example`, `package_name`, `timeout_seconds`), and provide an optional **Custom requirement** (interpreted by Gemini `gemini-3.5-flash-lite` into strictly validated JSON against the parsed OpenAPI catalogue, with automatic deterministic fallback; Python code generation stays deterministic and unfulfilled/missing capabilities are explicitly reported).
- **Generated Python package:** Includes `APIClient` (`httpx`), documented auth scaffolding, typed operation wrappers (e.g., `int` for `integer` parameters with runtime guards), `Accept: application/json` negotiation with explicit warnings for unsupported formats (such as XML), consistent `IntegrationAPIError` status/description handling, logging, `requirements.txt`, optional `.env.example`, and `README.md`.
- **Code Workspace, Validation & Remediation:** Inspect generated snapshots, run AST + `compile()` static validation and policy checks, review before/after diffs, and explicitly apply proposed fixes as new immutable versions.
- **Try It Out (offline fixtures), Processing Status & ZIP Download:** Simulate `GET` responses and error scenarios using local OpenAPI-derived fixtures (zero live calls), inspect persisted IndexedDB processing states (no fake queues or percentages), and download any generated package version as a ZIP archive.

## Run Offline Tests

From the repository root:

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
Pop-Location
```

```powershell
Push-Location frontend
npx.cmd tsc --noEmit
Pop-Location
```

## Optional Docker Sandbox (`sandbox/`)

An optional, assignment-level Docker sandbox lets you verify a generated ZIP package inside a disposable isolated container instead of on the host. It is intentionally separate from the web app's Try It Out workflow and **never executes generated Python on the host as a fallback**.

### Sandbox Architecture

- `sandbox/Dockerfile`: Minimal `python:3.12-slim` image that installs `httpx>=0.27,<1.0` once at build time, creates an unprivileged user (`runner`, UID/GID `10001`), and copies the checker and staged package read-only into `/app`.
- `sandbox/check_package.py`: Runs **inside the container** — bytecode-compiles every `.py` file, imports the generated package modules, starts an in-container loopback mock HTTP server (`127.0.0.1:0`), exercises exported operations with safe dummy arguments, verifies HTTP `404` raises `IntegrationAPIError(status_code=404)`, and prints structured JSON to stdout. Never contacts external APIs.
- `sandbox/run_sandbox.py`: Host-side CLI wrapper (stdlib only) that runs a Docker availability preflight check, stages the package into a clean temporary build context (validating ZIP paths against path traversal and size limits), builds a disposable image, runs the container with strict isolation flags, captures `stdout`/`stderr`/`exit_code`/`timed_out`, force-removes timed-out containers, and deletes the disposable image afterward.

### Security Controls

- **Automatic removal:** `--rm` (plus `docker rm -f` on timeout) and disposable image cleanup (`docker rmi -f`).
- **No network access:** `--network none`.
- **Non-root execution:** `--user 10001:10001` (`nologin` shell).
- **Read-only filesystem:** `--read-only` rootfs with limited writable storage via `--tmpfs /tmp:size=16m,noexec,nosuid,nodev`.
- **No host mounts:** Generated files are copied into the image build context; zero `-v`/`--mount` flags are used.
- **No inherited credentials:** Host environment variables are stripped (`PATH`, `DOCKER_HOST`, etc. only); no `-e`/`--env-file` flags are passed.
- **Privilege hardening:** `--cap-drop ALL` and `--security-opt no-new-privileges:true`.
- **Resource & time limits:** `--cpus 0.5`, `--memory 256m`, `--memory-swap 256m`, `--pids-limit 64`, and a strict execution timeout (`15s` default).
- **No host fallback:** If Docker CLI or the daemon is unavailable, `run_sandbox.py` immediately returns `status: "unavailable"` (exit code `2`).

### Run on a Docker-Enabled Machine

```powershell
.\backend\.venv\Scripts\python.exe sandbox\run_sandbox.py testData\petstore-verified-v1.zip
```

*(Pass any generated ZIP downloaded from the app if `testData\petstore-verified-v1.zip` is not present locally — `*.zip` files are ignored by `.gitignore`.)*

Optional flags: `--timeout 15 --memory 256m --cpus 0.5 --pids-limit 64`. Exit codes: `0` (passed), `1` (failed/timeout), `2` (Docker sandbox unavailable).

### What Has and Has Not Been Verified Locally

- **Verified locally (without Docker):**
  - Preflight check returning truthful `status: "unavailable"` (exit code `2`) when Docker CLI is absent.
  - Mocked unit tests (`backend/tests/test_sandbox_runner.py`) confirming build-context zip-slip rejection, exact `docker run` isolation flags, stripped env vars, no-host-fallback behavior, timeout forced cleanup, and exit/report parsing.
  - Offline compilation, imports, and loopback mock HTTP verification of `testData/petstore-verified-v1.zip` via `unittest`.
- **NOT verified locally (requires a Docker-enabled machine):**
  - Actual `docker build` of `sandbox/Dockerfile` and `python:3.12-slim` image pull.
  - Real `docker run` execution inside the container with `--network none`, `--read-only`, non-root UID `10001`, cgroup CPU/memory/PID enforcement, and real `httpx` inside the container.
  - **Mocked unit tests do not prove actual container execution or kernel-level isolation.**

## Documentation

- [SUBMISSION_UPDATED.md](SUBMISSION_UPDATED.md) — Architecture, requirement coverage, AI model choice and hybrid generation approach, security safeguards, validation and testing tiers, and known limitations.

## Notes & Persistence

Local projects, generation versions, validation reports, and mock test history are stored in browser IndexedDB and can be lost if site data is cleared. Combined-source (`Both`) ingestion, live provider calls, OAuth token exchanges, and real provider connectivity testing remain unavailable in this MVP.
