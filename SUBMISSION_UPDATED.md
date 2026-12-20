# API Integration Builder — Submission Document

A standalone, local-first **AI Integration Builder** prototype that uses Gemini to interpret natural-language integration requirements against an OpenAPI catalogue, then transforms the validated plan into inspectable, versioned, deterministic Python starter packages — with static validation, explicit proposed-fix remediation, offline fixture-based mock testing, local processing status, and an optional Docker sandbox runner.

> **Scope note:** Requirement interpretation makes an external Gemini API call when configured. The application does not call the target provider API, perform OAuth token exchanges, or execute generated Python code on the host. The OpenAPI document and relevant non-secret operation metadata are sent to Gemini; credentials, tokens, environment values, and raw secret values are not. Real Docker runtime verification remains outstanding.

---

## 1. Assignment Requirement Audit

| Requirement | Classification | Evidence & Honest Gaps |
| --- | --- | --- |
| **API client generation** | **Implemented and verified** | `backend/app/codegen.py` deterministically generates a complete Python package (`APIClient` using `httpx`, `config.py`, `auth.py`, `exceptions.py`, `operations/`, optional `requirement_helpers.py`, `pagination.py`, `requirements.txt`, `.env.example`, `README.md`). Verified via `py_compile`, `importlib`, static validation, and ZIP export (`testData/petstore-verified-v1.zip`). |
| **Authentication setup** | **Implemented and verified** *(scaffolding only; OAuth exchange not implemented)* | Generates environment-variable-only scaffolding for `apiKey` (header/query), HTTP `bearer`, HTTP `basic`, and `oauth2`/`openIdConnect` bearer token metadata (including documented scopes). Never hardcodes secrets or performs real OAuth exchanges. Verified in `test_codegen.py`, `test_generated_package_validity.py`, and `test_petstore_corrections.py`. |
| **Code to retrieve users and usage data** | **Demonstrated through a controlled mock** | `backend/tests/fixtures/sample_contacts.yaml` includes `GET /users`, `GET /users/{userId}`, `GET /events` (usage/activity-style events), and `GET /health`; `catalogue.yaml` includes `GET /orders`. Generated wrappers retain exact OpenAPI types (`int` for `int64` `petId`, runtime guards), `Accept: application/json`, and source JSON Pointers. Exercised against local loopback mock HTTP servers in `unittest` — **no dedicated live SaaS usage API is called**. |
| **Error handling** | **Implemented and verified** *(offline mock HTTP)* | Generated `IntegrationAPIError` carries `status_code`, `response_text` (truncated to 300 chars), `method`, `path`, and `documented_description` from the spec (e.g., `400: Invalid ID supplied`, `404: Pet not found`), plus explicit `MissingCredentialsError`, `TimeoutException`, invalid JSON, and unexpected non-JSON `Content-Type` errors. Verified against local loopback mock HTTP server (`test_petstore_corrections.py`, `test_generated_package_validity.py`). |
| **Pagination** | **Implemented and verified** *(explicit `x-pagination` only)* | Generates `pagination.py` (`iter_documented_pages`) **only** when the OpenAPI operation provides an explicit `x-pagination` object. Ambiguous pagination-like parameters (`cursor`, `page_size`, `limit`, etc.) intentionally emit a warning rather than guessing traversal logic. Verified via loopback mock HTTP multi-page test in `test_generated_package_validity.py`. |
| **Logging** | **Implemented and verified** | Generated `client.py` uses Python stdlib `logging.getLogger("generated_<package>")`, logging `INFO` for outgoing method/path and `ERROR` for failures/timeouts without logging tokens, headers, or credentials. Verified via `assertLogs` in `test_generated_package_validity.py`. |
| **UI design** | **Implemented and verified** | All 8 core Stitch V6 screens (`v6_01`–`v6_08`) implemented in Next.js 16 App Router with consistent palette, typography, spacing, navigation, responsive layouts (`1440px`, `760px`, `420px`), and zero console/page errors. Minor deferred items tracked in `UI_POLISH_BACKLOG.md`. |
| **Safeguards and security considerations** | **Implemented and verified** *(Docker runtime unverified locally)* | Strict SSRF protection for URL ingestion (blocks non-HTTP(S), non-80/443 ports, credentials, localhost/private/link-local/IPv4-mapped IPs, re-validates redirects, pins resolved IP with SNI, rejects HTML, 2 MB / 10s caps), server URL credential stripping, zip-slip archive validation, secret scanning in static validation, explicit user approval for proposed fixes, offline fixture-only Try It Out, no host execution fallback, and hardened `sandbox/Dockerfile` + `sandbox/run_sandbox.py`. **Gap:** actual Docker execution could not be verified on this host (Docker/Podman/WSL absent). |
| **Functional prototype** | **Implemented and verified** | Full end-to-end local browser workflow tested on `sample_contacts.yaml`, `catalogue.yaml`, and public `https://petstore3.swagger.io/api/v3/openapi.json`: Create → Upload or URL ingest → Discover/filter/select → Configure → Custom requirement analysis → Generate → Code Workspace → Static Validation & Remediation → Offline Mock Tests → Processing Status → ZIP Download. **Gap:** production `next build --webpack` was not re-run while the existing `next dev` server remained running (Windows sandbox `EPERM` lock in `.next/`). |
| **AI requirement interpretation** | **Implemented and verified** *(Gemini planner; deterministic fallback)* | `backend/app/requirement_planner.py` uses Google’s official `google-genai` SDK. A real Gemini API smoke test succeeded with `gemini-3.5-flash-lite`. Structured output is schema-validated and cross-checked against the OpenAPI operation/parameter allow-list; invented items are rejected. Missing key, unsupported model, malformed response, or API failure falls back to deterministic analysis. Python code generation remains deterministic. |

### Genuine Gaps Summary
1. **XML response parsing unsupported:** Operations documenting both `application/json` and `application/xml` send `Accept: application/json`, verify response `Content-Type`, and warn explicitly that XML is not parsed.
2. **No live provider calls or OAuth exchange:** Real connectivity checks, token acquisition/refresh, and write/non-GET (`POST`/`PUT`/`DELETE`/`PATCH`) operations are intentionally excluded from this read-only MVP.
3. **Docker sandbox runtime unverified locally:** Docker Desktop, Podman, and WSL are not installed on this machine; `sandbox/run_sandbox.py` was verified via mocked unit tests and live preflight (`status: "unavailable"`, exit code `2`), **not** via real container execution.
4. **`httpx` test/runtime dependency:** `httpx==0.29.0` is installed in `backend/.venv` and declared for the generated package; offline loopback tests exercise the real `httpx` client.
5. **Synchronous execution & browser-only persistence:** Projects live in browser IndexedDB (no database/auth/user accounts). Background queues and resumable jobs are marked `Unavailable`.
6. **Combined-source (`Both`) ingestion deferred:** File upload and direct OpenAPI URL ingestion work; combining both in one project is disabled (`Coming later`).
7. **Production build / ESLint tooling caveats:** The production frontend build was not rerun during this verification pass. The earlier Windows `EPERM` lock occurred when attempting a build while `next dev` was running; `frontend/eslint.config.mjs` also has a pre-existing `FlatCompat` circular-structure issue.

---

## 2. Problem Understanding & Product Vision

Building reliable third-party API integrations manually is repetitive and error-prone: developers must read inconsistent OpenAPI specs, extract authentication schemes, guard parameter types, write error/logging boilerplate, and avoid accidentally introducing guessed endpoints or leaked credentials.

**Vision:** Provide a safe, spec-grounded **Integration Builder** where a user supplies an OpenAPI/Swagger specification and an optional plain-English requirement, reviews exactly what the API documents, generates a clean versioned starter package deterministically, inspects and validates every line, optionally simulates responses offline, and downloads an executable package they control in their own environment.

---

## 3. Target Users & Primary Workflow

**Target users:** Application developers, solutions engineers, and internal platform teams creating read-only API client integrations from vendor OpenAPI specifications without sharing live credentials with a code-generation tool.

**Primary end-to-end workflow:**
1. **Projects Workspace (Screen 01):** Browse local projects, search/filter by status, see real validation issues, or start a new project.
2. **Create Project (Screen 02):** Provide a direct OpenAPI JSON/YAML **file** or public **URL**, optionally describe a **Custom requirement**, name the project, and generate.
3. **Project Overview (Screen 03):** Inspect readiness summary (`Download`, `Code Health`, real `Authentication` status), included features, key files, selected operations, and **Requirement analysis** (matched ops + explicit limitations).
4. **Configure (Screen 06):** Browse/search/filter operations by method/tag, toggle `GET` selections (non-GET visibly locked `Read-only MVP`), adjust supported Code Features (`README`, `.env.example`) and Advanced Settings (`package_name`, `timeout_seconds`), replace spec with confirmation, and regenerate immutable versions.
5. **Code Workspace (Screen 04):** Explore the real generated file tree, open tabs, inspect line-numbered syntax, review the Code Health popover, jump to Problems, inspect Output logs, or run predefined read-only Terminal inspection chips.
6. **Validation & Remediation (Screens 05 & 05b):** Run deterministic AST + `compile()` + security/policy checks, review before/after diffs, dismiss or explicitly **Apply fix** (appending a new immutable version), and re-validate.
7. **Try It Out (Screen 07):** Optionally simulate `GET` requests against local OpenAPI-derived fixtures or custom JSON (`200`, `401`, `404`, `500`, invalid JSON, missing path param), with version-scoped history.
8. **Processing Status (Screen 08):** Inspect real persisted lifecycle states, timestamps, confirmed findings, and immutable version snapshots, then download the ZIP archive.

---

## 4. Key Product Decisions & Trade-offs

| Decision | Rationale | Trade-off |
| --- | --- | --- |
| **Deterministic code generation over unrestricted LLM output** | Guarantees reproducible output, exact OpenAPI parameter types, source JSON Pointer traceability, and zero hallucinated endpoints or silently invented pagination. | Less flexible for free-form business logic or custom data transformations. |
| **Read-only `GET` operations in MVP** | Reduces blast radius while proving full spec-to-package lifecycle safely. | Write operations (`POST`/`PUT`/`PATCH`/`DELETE`) are catalogued and visible but locked. |
| **Browser IndexedDB persistence** | Zero database/auth setup required to run locally; keeps project data on the user's machine. | Data is scoped to one browser profile and can be cleared if site data is reset. |
| **Immutable generation versions** | Applying a fix or regenerating never silently overwrites an earlier snapshot; users can compare or download any version. | Multiple sequential single-line fixes create multiple versions. |
| **Python output only (`httpx`)** | Focuses engineering depth on one clean, idiomatic, typed target instead of shallow multi-language templates. | TypeScript and Go remain visibly disabled (`Coming later`). |
| **Explicit refusal of ambiguous behavior** | Missing servers stay `""`; relative servers without `source_url` stay relative with a warning; ambiguous pagination does not invent loops; XML is explicitly warned rather than silently broken. | Requires explicit user input in edge cases (e.g., setting `API_BASE_URL`). |

---

## 5. Architecture & Component Responsibilities

```mermaid
flowchart LR
  User["Browser UI (Next.js 16 / React 19)"] --> IDB["Browser IndexedDB (Projects, Versions, Validation, Mock History)"]
  User --> Proxy["Same-Origin Next.js API Proxy (/api/*)"]
  Proxy --> FastAPI["FastAPI Backend (backend/app/)"]
  FastAPI --> Spec["openapi_catalogue.py + url_ingestion.py (Upload & SSRF-Safe Fetch)"]
  FastAPI --> Gen["codegen.py (Deterministic Python Package + Requirement Analysis)"]
  FastAPI --> Val["validation.py (AST, compile(), Policy, Proposed Fixes)"]
  FastAPI --> Mock["mock_testing.py (Zero-Network OpenAPI Fixture Simulator)"]
  Sandbox["Optional Docker Sandbox CLI (sandbox/run_sandbox.py)"] -. "Isolated build/run (Docker host required)" .-> Gen
```

- **`frontend/app/`**: App Router pages for Screens 01–08 and same-origin proxy handlers (`/api/health`, `/api/specs`, `/api/specs/from-url`, `/api/generation`, `/api/generation/archive`, `/api/validation`, `/api/validation/apply-fix`, `/api/mock-tests/run`).
- **`frontend/components/`**: Focused, typed views matching Stitch V6 exports (`app-shell.tsx`, `project-builder.tsx`, `configure-workspace.tsx`, `project-overview.tsx`, `code-workspace.tsx`, `validation-report.tsx`, `try-it-out-workspace.tsx`, `processing-status.tsx`).
- **`frontend/lib/`**: IndexedDB persistence (`project-store.ts`) and typed action modules (`generation-actions.ts`, `validation-actions.ts`, `mock-test-actions.ts`).
- **`backend/app/`**: Stateless FastAPI endpoints covering spec upload/URL ingestion, deterministic Python generation, static validation & fix verification, and offline fixture mock testing.
- **`sandbox/`**: Standalone optional Docker isolation wrapper (`Dockerfile`, `check_package.py`, `run_sandbox.py`) kept separate from the web server so the app never executes generated code on the host.

---

## 6. AI Model Choice & Hybrid AI + Deterministic Approach

> **Status:** Implemented for natural-language requirement interpretation. A real Gemini API smoke test succeeded; deterministic fallback is retained. Code generation and validation remain deterministic.

### Implemented Gemini Planner

- SDK: Google’s official `google-genai` Python SDK (`google-genai==1.75.0` in the verified environment).
- Configuration: `GEMINI_API_KEY` and `GEMINI_MODEL` are read from `backend/.env` via `python-dotenv`; `.env` and `.env.*` are excluded from Git while `.env.example` is retained.
- Model verified in the live smoke test and browser workflow: `gemini-3.5-flash-lite`.
- Request controls: temperature `0`, 15-second timeout, and at most two retries for transient 429/5xx/timeout failures; authentication and other non-retryable 4xx errors are not retried.
- Input boundary: requirement text and sanitized, relevant OpenAPI operation metadata only. No API credentials, tokens, `.env` contents, or raw secret values are sent.
- Output boundary: structured plan validated with Pydantic/schema checks and checked against actual operation IDs and parameter allow-lists. Invalid or invented suggestions are rejected.
- Fallback: deterministic analysis is used when the key is absent, model configuration is unsupported, Gemini fails, or its response is invalid. The UI exposes Gemini/model/confidence or the deterministic fallback reason.
- Real verification: one live Gemini smoke test succeeded using `sample_contacts.yaml` and the requirement “List events for a date range and create a webhook”. The UI subsequently showed Gemini, `gemini-3.5-flash-lite`, and `GET /events`, and correctly reported undocumented date filters and unsupported webhook creation. Gemini confidence values can vary between runs (not guaranteed to be `high`); the demonstrated browser run returned `high` confidence.

### Why Not Unrestricted LLM Code Generation?
Relying purely on an LLM to emit entire API client packages creates severe reliability and security risks:
- **Hallucinated capabilities:** LLMs frequently invent endpoints, query parameters, pagination cursor fields, or OAuth endpoints that do not exist in the vendor specification.
- **Subtle runtime bugs:** Minor import mistakes, wrong parameter types (`str` instead of `int`), dropped timeouts, or swallowed HTTP errors slip past casual review.
- **Non-determinism & credential risk:** Regenerating the same spec can yield inconsistent layouts, and sending internal specs/env context to external model APIs raises privacy concerns.

### Recommended Hybrid Architecture (AI for Intent + Deterministic Generator for Structure)
| Layer | Role | Recommended Model Tier |
| --- | --- | --- |
| **1. Natural-language intent & requirement mapping** | `backend/app/requirement_planner.py` sends the requirement and relevant non-secret OpenAPI metadata to Gemini and requests a structured plan: matched operations, parameters/filters, missing information, unsupported capabilities, confidence, and rejected suggestions. | **Gemini `gemini-3.5-flash-lite`** (configurable via `GEMINI_MODEL`), temperature `0`, 15-second timeout, bounded retries for transient failures, strict Pydantic/schema validation, and operation/parameter allow-listing. |
| **2. Core package generation** | Emit `client.py`, `config.py`, `auth.py`, `exceptions.py`, `operations/*.py`, `pagination.py`, `README.md`, and `.env.example`. | **Deterministic code generator** (`backend/app/codegen.py`) — guaranteed valid syntax, exact types, zero hallucinated paths, and reproducible SHA-256 provenance. |
| **3. Static validation & fix proposals** | Verify AST, bytecode compile, relative imports, dependencies, secrets, read-only policy, and safe diffs. | **Deterministic validator** (`backend/app/validation.py`) — zero model guesswork; explicit user approval required before creating a new version. |
| **4. Optional explanation / remediation assist** | Translate validation findings or complex API docs into plain-language summaries for non-expert users. | Fast, low-cost reasoning/flash model operating strictly on sanitized metadata (never on credentials or `.env` values). |

This separation keeps AI strictly where ambiguity lives (human intent) while keeping security, types, authentication, and network code deterministic and auditable. Gemini output is never treated as executable code or trusted catalogue data; it is validated against the parsed OpenAPI catalogue before use. If Gemini is unavailable or its response is invalid, the deterministic requirement analyser remains available and the UI identifies the fallback and reason.

---

## 7. OpenAPI Parsing & Operation Selection

- Accepts UTF-8 OpenAPI 3.x and Swagger 2.0 specifications in `.json`, `.yaml`, or `.yml` (max `2 MB`).
- Rejects recursive YAML aliases and external `$ref` paths (`bundle references into one document`).
- Validates documents via `openapi-spec-validator` before normalizing operations with exact OpenAPI JSON Pointer IDs (e.g., `#/paths/~1pet~1{petId}/get`).
- **URL ingestion** feeds fetched bytes through the exact same `decode_and_validate()` + `build_catalogue()` pipeline, ensuring identical catalogues and generated packages regardless of source.
- **Custom requirement analysis** uses Gemini when configured to map user intent to the parsed OpenAPI catalogue. The response is strictly validated and cross-checked against real operation IDs and documented parameters; invented operations/parameters are rejected. Deterministic token/tag/parameter matching is retained as a fallback. Matching selected GET operations produce `{pkg}/requirement_helpers.py` (`run_requirement_workflow`); missing filters, unselected GET ops, non-GET/write/webhook asks, and unsupported capabilities are reported honestly.

---

## 8. Generated Code Structure

Historical Petstore verification example from `testData/petstore-verified-v1.zip` (all 4 intentionally selected operations; the current Contacts Sync Demo uses Version 3 with only `GET /events` selected):

```text
integration/
├── __init__.py                         # Exports APIClient
├── auth.py                             # Reads configured schemes from env only
├── client.py                           # Reusable synchronous httpx.Client wrapper
├── config.py                           # BASE_URL (from spec/source_url), TIMEOUT_SECONDS, AUTH_CONFIG
├── exceptions.py                       # IntegrationAPIError (rich status/detail) & MissingCredentialsError
├── pagination.py                       # Optional: emitted ONLY for explicit x-pagination
├── requirement_helpers.py              # Optional: emitted ONLY when requirement matches selected GET ops
└── operations/
    ├── __init__.py                     # Clean relative re-exports of selected ops only
    ├── getpetbyid_cf439c7e.py          # GET /pet/{petId} (petid: int + runtime guard + Accept: application/json)
    ├── loginuser_46a42122.py           # GET /user/login
    ├── logoutuser_3c1b70af.py          # GET /user/logout
    └── getuserbyname_343bec3d.py       # GET /user/{username}
.env.example                            # Empty placeholders only (zero secrets)
requirements.txt                        # httpx>=0.27,<1.0
README.md                               # Accurate setup, auth, typed usage example (getpetbyid(client, 1)), limitations
```

---

## 9. Authentication, Error Handling, Pagination & Logging

- **Authentication:** Maps documented `apiKey` (header/query), HTTP `bearer`, HTTP `basic`, and `oauth2`/`openIdConnect` bearer token schemes to empty environment-variable placeholders in `.env.example` and `os.getenv(...)` lookups in `config.py`. Fails loudly with `MissingCredentialsError` if a required scheme has no env value configured. OAuth token exchange is intentionally not implemented.
- **Error handling:** `IntegrationAPIError` retains `status_code`, `response_text` (truncated to `<=300` chars), `method`, `path`, and `documented_description` extracted directly from the spec's 4xx/5xx `responses` entries (e.g., `HTTP 404 on GET /pet/999: Pet not found: {"message":"not in store"}`). Also handles `TimeoutException`, invalid JSON, and unexpected non-JSON `Content-Type` cleanly without leaking auth headers.
- **Pagination:** `iter_documented_pages()` is emitted **only** for explicit `x-pagination` mappings. Ambiguous hints (`page_size`, `cursor`, `limit`) generate a warning instead of guessed traversal.
- **Logging:** Uses `logging.getLogger("generated_<package>")` emitting `INFO` (method + path) and `ERROR` (status/exception class + method + path), keeping credentials and response payloads out of logs.

---

## 10. Validation, Testing & Verification Approach

The prototype clearly distinguishes four verification tiers and never conflates them:

1. **Static & policy checks** (browser Validation Report via `backend/app/validation.py`): AST parse + built-in `compile()`, relative import graph resolution, `requirements.txt`, README Python snippet syntax, hardcoded secret scan, `.env.example` placeholder hygiene, OpenAPI provenance pointers, and read-only execution policy (`no subprocess`, `no eval/exec`, `GET` only).
2. **Offline bytecode compile & loopback mock HTTP tests** (`backend/tests/` — **68/68 passed**): `py_compile`, `importlib`, and local `ThreadingHTTPServer` tests covering generated packages and API client behaviour using the real `httpx==0.29.0` dependency. Additional requirement-planner tests cover valid structured output, malformed JSON/schema, invented operations/parameters, missing-key fallback, timeout, and bounded retry behaviour.
3. **Offline UI fixture simulation** (Try It Out screen): derives deterministic sample responses from the uploaded spec or validates custom JSON locally (`is_simulated: true`, `executed_python: false`, `live_network_call: false`). Contacts Sync Demo Version 3 produced a simulated `200 OK` schema-fixture pass and a simulated `404 Not Found` failure; neither made a provider network call.
4. **Real target-provider connectivity:** **Unavailable in MVP** (visibly marked `Not run` / `Unavailable` across Validation Report and Try It Out). This is distinct from the successful real Gemini API request used for requirement interpretation.

---

## 11. Sandbox Architecture & Verification Status

- **`sandbox/Dockerfile`**: `python:3.12-slim`, installs `httpx>=0.27,<1.0` at build time, non-root `runner` (`10001:10001`, `nologin`), read-only `/app/check_package.py` and `/app/package`.
- **`sandbox/check_package.py`**: Runs strictly inside the container against an in-container loopback mock HTTP server (`127.0.0.1:0`).
- **`sandbox/run_sandbox.py`**: Docker CLI/daemon preflight check, zip-slip-checked temporary build context (no host bind mounts), locked-down `docker run` flags (`--rm`, `--network none`, `--user 10001:10001`, `--read-only`, `--tmpfs /tmp:size=16m,noexec,nosuid,nodev`, `--cap-drop ALL`, `--security-opt no-new-privileges:true`, `--cpus 0.5`, `--memory 256m`, `--memory-swap 256m`, `--pids-limit 64`), stripped env vars, hard timeout with forced `docker rm -f`, disposable image removal, and **zero host fallback**.
- **Verification status:**
  - *Verified locally:* 8 mocked unit tests (`backend/tests/test_sandbox_runner.py`), `py_compile`, and real CLI preflight returning `status: "unavailable"` (exit code `2`) on this host.
  - *Not verified locally:* Real `docker build` and `docker run` execution (Docker Desktop, Podman, and WSL are not installed on this machine). **Mocked tests do not prove actual container isolation.**

---

## 12. Security Safeguards & Known Limitations

**Safeguards implemented:**
- SSRF-hardened URL ingestion (HTTP/HTTPS ports `80`/`443` only, blocks private/loopback/link-local/reserved/IPv4-mapped IPs, DNS-pinned connection with TLS SNI, redirect re-validation up to 5 hops, HTML rejection, 2 MB / 10s limits).
- Server URL credential/query/fragment stripping before writing `config.py` or `.env.example`.
- Zip-slip / path-traversal / drive-letter / 16 MB validation in both archive download and sandbox build-context staging.
- Same-origin Next.js API proxy keeping backend URL server-side.
- Secret scanning in static validation and strict redaction (`[REDACTED]`) in Try It Out previews.
- No arbitrary shell access (Code Workspace Terminal offers predefined read-only inspection chips only).
- No silent mutation of generated files (fixes always append new immutable versions after explicit approval).

**Known limitations:**
- Read-only `GET` operations only; no write endpoints or OAuth token exchanges.
- JSON response parsing only; XML is warned and not parsed.
- Browser-only IndexedDB persistence (no server database or user accounts).
- Synchronous processing only (no background queues, resumable jobs, or fake progress percentages).
- No live target-provider calls or OAuth exchange; Gemini is used only for requirement interpretation. Docker runtime remains unverified locally.
- `httpx==0.29.0` is installed in `backend/.venv` and declared in the generated package dependencies; the earlier compatibility-shim caveat no longer applies.
- Pre-existing `frontend/eslint.config.mjs` circular-structure error (`eslint-config-next@16.5.1` on ESLint `9.39.5`).

---

## 13. Future Improvements

1. **Expand structured LLM requirement planning** with additional provider/model options and richer explanations, while retaining strict schema validation, OpenAPI allow-listing, deterministic generation, and deterministic fallback.
2. **Verify `sandbox/` on a Docker-enabled host** and optionally expose opt-in container runs from Validation Report behind a feature flag.
3. **Full XML response parsing & write-operation opt-in** (behind explicit confirmation gates).
4. **Full JSON Schema Draft 2020-12 validation** for custom fixtures in Try It Out.
5. **Batch file-level remediation diffs** for multiple related validation issues.
6. **Server-side persistence & multi-user auth** plus optional multi-language generators (TypeScript, Go).
7. **Async background job queue** with real progress events for large multi-hundred-endpoint specs.
