"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import {
  getProject,
  normalizeGenerationOptions,
  type MockTestRunRecord,
  type MockTestScenario,
  type StoredProject,
} from "@/lib/project-store";
import { downloadGenerationZip } from "@/lib/generation-actions";
import {
  clearMockTestsForVersion,
  mockTestsForVersion,
  runAndStoreMockTest,
} from "@/lib/mock-test-actions";

type CatalogueOperation = {
  id: string;
  method: string;
  path: string;
  operation_id?: string | null;
  summary?: string | null;
};

type Catalogue = {
  api?: { title?: string | null; version?: string | null };
  operations?: CatalogueOperation[];
};

type SpecParam = {
  name: string;
  in: string;
  required: boolean;
  description?: string;
  defaultValue: string;
};

const SCENARIO_OPTIONS: Array<{ value: MockTestScenario; label: string; hint: string }> = [
  { value: "schema_200", label: "Schema fixture (200 OK)", hint: "Deterministic sample derived from OpenAPI schema/example" },
  { value: "custom_json", label: "Custom JSON fixture", hint: "Validate your own sample JSON against the response schema" },
  { value: "error_401", label: "Simulated 401 Unauthorized", hint: "Preview redacted auth failure handling" },
  { value: "error_404", label: "Simulated 404 Not Found", hint: "Preview missing-resource error response" },
  { value: "error_500", label: "Simulated 500 Server Error", hint: "Preview upstream provider failure response" },
];

function scenarioLabel(scenario: MockTestScenario): string {
  return SCENARIO_OPTIONS.find((item) => item.value === scenario)?.label ?? scenario;
}

function statusPillInfo(status: "idle" | "running" | "unavailable" | MockTestRunRecord["status"]) {
  if (status === "running") return { label: "Running…", tone: "is-running" };
  if (status === "unavailable") return { label: "Unavailable", tone: "is-muted" };
  if (status === "passed") return { label: "Simulated pass", tone: "is-pass" };
  if (status === "warning") return { label: "Simulated warning", tone: "is-warn" };
  if (status === "failed") return { label: "Simulated failure", tone: "is-error" };
  return { label: "Not run yet", tone: "is-muted" };
}

function resolveSpecParams(
  spec: Record<string, unknown> | null | undefined,
  path: string,
): SpecParam[] {
  if (!spec || typeof spec !== "object") return [];
  const paths = spec.paths as Record<string, Record<string, unknown>> | undefined;
  const pathItem = paths?.[path];
  if (!pathItem || typeof pathItem !== "object") return [];
  const getOp = pathItem.get as Record<string, unknown> | undefined;
  if (!getOp || typeof getOp !== "object") return [];

  const merged = new Map<string, SpecParam>();
  const collect = (list: unknown) => {
    if (!Array.isArray(list)) return;
    for (const raw of list) {
      if (!raw || typeof raw !== "object") continue;
      const p = raw as Record<string, unknown>;
      const name = typeof p.name === "string" ? p.name : "";
      const loc = typeof p.in === "string" ? p.in.toLowerCase() : "";
      if (!name || (loc !== "path" && loc !== "query")) continue;
      const schema = (p.schema && typeof p.schema === "object" ? p.schema : {}) as Record<string, unknown>;
      const sample =
        p.example !== undefined
          ? String(p.example)
          : schema.example !== undefined
            ? String(schema.example)
            : schema.default !== undefined
              ? String(schema.default)
              : loc === "path"
                ? `sample_${name.toLowerCase()}_01`
                : "";
      merged.set(`${loc}:${name}`, {
        name,
        in: loc,
        required: Boolean(p.required),
        description: typeof p.description === "string" ? p.description : undefined,
        defaultValue: sample,
      });
    }
  };
  collect(pathItem.parameters);
  collect(getOp.parameters);
  return [...merged.values()];
}

function authPreviewLabel(spec: Record<string, unknown> | null | undefined): string {
  if (!spec || typeof spec !== "object") return "Authorization: None documented";
  const components = spec.components as Record<string, unknown> | undefined;
  const schemes = (components?.securitySchemes ?? spec.securityDefinitions) as Record<string, Record<string, unknown>> | undefined;
  if (!schemes || typeof schemes !== "object") return "Authorization: None documented";
  const first = Object.values(schemes)[0];
  if (!first) return "Authorization: None documented";
  const type = String(first.type ?? "").toLowerCase();
  if (type === "http") return `Authorization: ${String(first.scheme ?? "bearer")} [REDACTED]`;
  if (type === "oauth2") return "Authorization: Bearer [REDACTED]";
  if (type === "apikey") return `${String(first.name ?? "X-API-Key")}: [REDACTED]`;
  return "Authorization: [REDACTED]";
}

export default function TryItOutWorkspace({ projectId }: { projectId: string }) {
  const [project, setProject] = useState<StoredProject | null>(null);
  const [activeVersionId, setActiveVersionId] = useState("");
  const [selectedOpId, setSelectedOpId] = useState("");
  const [scenario, setScenario] = useState<MockTestScenario>("schema_200");
  const [paramValues, setParamValues] = useState<Record<string, string>>({});
  const [customJson, setCustomJson] = useState('{\n  "id": "sample_01",\n  "name": "Ada Lovelace"\n}');
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [clearingHistory, setClearingHistory] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    getProject(projectId)
      .then((value) => {
        if (!active) return;
        setProject(value);
        const latest = value?.generationVersions.at(-1);
        if (latest) setActiveVersionId(latest.id);
      })
      .catch((reason) => {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load project data.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [projectId]);

  const versions = project?.generationVersions ?? [];
  const activeVersionIndex = versions.findIndex((v) => v.id === activeVersionId);
  const activeVersionNumber = activeVersionIndex >= 0 ? activeVersionIndex + 1 : versions.length;
  const activeVersion = (activeVersionIndex >= 0 ? versions[activeVersionIndex] : versions.at(-1)) ?? null;
  const activeOptions = normalizeGenerationOptions(activeVersion?.options ?? project?.generationOptions);

  const catalogue = (project?.catalogue as Catalogue | null) ?? null;
  const availableOperations = useMemo(() => {
    if (!activeVersion) return [];
    const allowed = new Set(activeVersion.operationIds ?? []);
    const allOps = catalogue?.operations ?? [];
    return allOps.filter((op) => op.method.toUpperCase() === "GET" && (allowed.size === 0 || allowed.has(op.id)));
  }, [activeVersion, catalogue]);

  useEffect(() => {
    if (!availableOperations.length) {
      setSelectedOpId("");
      return;
    }
    if (!availableOperations.some((op) => op.id === selectedOpId)) {
      setSelectedOpId(availableOperations[0].id);
    }
  }, [availableOperations, selectedOpId]);

  const selectedOperation = availableOperations.find((op) => op.id === selectedOpId) ?? availableOperations[0] ?? null;

  const specParams = useMemo(() => {
    if (!selectedOperation) return [];
    return resolveSpecParams(project?.sourceSpecification, selectedOperation.path);
  }, [project?.sourceSpecification, selectedOperation]);

  useEffect(() => {
    const next: Record<string, string> = {};
    for (const param of specParams) {
      next[param.name] = param.defaultValue;
    }
    setParamValues(next);
  }, [selectedOperation?.id, activeVersion?.id, specParams]);

  const versionHistory = useMemo(
    () => mockTestsForVersion(project, activeVersion?.id),
    [project, activeVersion?.id],
  );

  useEffect(() => {
    if (!versionHistory.length) {
      setSelectedRunId(null);
      return;
    }
    if (!selectedRunId || !versionHistory.some((r) => r.id === selectedRunId)) {
      setSelectedRunId(versionHistory[0].id);
    }
  }, [versionHistory, selectedRunId]);

  const displayedRun = versionHistory.find((r) => r.id === selectedRunId) ?? null;

  const hasSourceSpec = Boolean(project?.sourceSpecification);
  const mockUnavailableReason = !activeVersion
    ? "No generated package exists yet. Generate a Python package first before running optional simulated fixture tests."
    : !hasSourceSpec
      ? "The uploaded OpenAPI specification is not available for this project. Replace it in Configure to enable schema-derived mock fixtures."
      : availableOperations.length === 0
        ? "This generated version contains no eligible read-only GET operations to test."
        : null;

  const currentPill = running
    ? statusPillInfo("running")
    : mockUnavailableReason
      ? statusPillInfo("unavailable")
      : displayedRun
        ? statusPillInfo(displayedRun.status)
        : statusPillInfo("idle");

  async function handleRunMockTest() {
    if (!activeVersion || !selectedOperation || mockUnavailableReason) return;
    setRunning(true);
    setError("");
    try {
      const result = await runAndStoreMockTest({
        projectId,
        versionId: activeVersion.id,
        operationId: selectedOperation.id,
        method: selectedOperation.method,
        path: selectedOperation.path,
        scenario,
        params: paramValues,
        customJson: scenario === "custom_json" ? customJson : undefined,
      });
      setProject(result.project);
      setSelectedRunId(result.record.id);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not run simulated mock test.");
    } finally {
      setRunning(false);
    }
  }

  async function handleClearHistory() {
    if (!activeVersion || versionHistory.length === 0) return;
    setClearingHistory(true);
    setError("");
    try {
      const updated = await clearMockTestsForVersion(projectId, activeVersion.id);
      setProject(updated);
      setSelectedRunId(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not clear test history.");
    } finally {
      setClearingHistory(false);
    }
  }

  async function handleDownloadZip() {
    if (!activeVersion || !project) return;
    setDownloadBusy(true);
    setError("");
    try {
      await downloadGenerationZip(project.name, activeVersion, activeVersionNumber);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "ZIP download failed.");
    } finally {
      setDownloadBusy(false);
    }
  }

  if (loading) return <div className="loading-card" role="status">Loading Try It Out…</div>;
  if (!project) {
    return (
      <section className="overview-error">
        <h1>Project unavailable</h1>
        <p>{error || "This project is not stored in this browser."}</p>
        <Link href="/projects" className="secondary-button">Back to Projects</Link>
      </section>
    );
  }

  return (
    <div className="tio-page">
      {/* Header matching V6 Screen 07 */}
      <header className="tio-header">
        <div className="tio-header-copy">
          <div className="tio-title-row">
            <h1>{project.name}</h1>
            <span className={`v6-ov-status-pill ${activeVersion ? "is-generated" : "is-draft"}`} role="status">
              <span className="material-symbols" aria-hidden="true">
                {activeVersion ? "check_circle" : "pending"}
              </span>
              {activeVersion ? "Package Ready" : "Not generated"}
            </span>
          </div>
          <p>
            Testing is optional — you can download your generated code at any time without running mock tests.
          </p>
        </div>

        <div className="tio-header-actions">
          {versions.length > 0 && (
            <label className="cw-version-label">
              <span>Version</span>
              <select
                aria-label="Mock testing version"
                value={activeVersion?.id ?? ""}
                onChange={(event) => {
                  setActiveVersionId(event.target.value);
                  setSelectedRunId(null);
                  setError("");
                }}
              >
                {versions.map((version, index) => (
                  <option key={version.id} value={version.id}>
                    Version {index + 1}{version.appliedFix ? " (fix applied)" : ""} · {new Date(version.createdAt).toLocaleString()}
                  </option>
                ))}
              </select>
            </label>
          )}
          <button
            type="button"
            className="primary-button"
            disabled={!activeVersion || downloadBusy}
            onClick={handleDownloadZip}
          >
            <span className="material-symbols" aria-hidden="true">download</span>
            {downloadBusy ? "Preparing ZIP…" : "Download Code"}
          </button>
        </div>
      </header>

      {/* Clear Simulated Mock Disclaimer Banner (V6 Screen 07) */}
      <aside className="tio-disclaimer" role="note">
        <div className="tio-disclaimer-main">
          <span className="material-symbols" aria-hidden="true">science</span>
          <p>
            Simulated fixture testing uses local sample responses derived from your OpenAPI specification. It does not execute generated Python or connect to the real{" "}
            {(() => {
              const title = catalogue?.api?.title?.trim();
              if (!title) return "provider API";
              return /\bapi$/i.test(title) ? title : `${title} API`;
            })()}.
          </p>
        </div>
        <span className="tio-sample-badge">Mock sample data</span>
      </aside>

      {error && <div className="error-message tio-error" role="alert">{error}</div>}

      {/* Main Mock Execution Card */}
      <section className="tio-card" aria-label="Mock execution">
        <div className="tio-card-head">
          <div className="tio-card-head-copy">
            <div className="tio-card-title-row">
              <h2>Mock execution</h2>
              <span id="mock-status-pill" className={`tio-status-pill ${currentPill.tone}`} role="status">
                {currentPill.label}
              </span>
            </div>
            <p>
              {mockUnavailableReason
                ? "Fixture-based simulation is unavailable for this package state."
                : `Simulates documented GET operations from Version ${activeVersionNumber} (package ${activeOptions.packageName}) against local fixtures.`}
            </p>
          </div>
          {!mockUnavailableReason && (
            <button
              id="run-mock-btn"
              type="button"
              className="secondary-button tio-run-btn"
              disabled={running || !selectedOperation}
              onClick={handleRunMockTest}
            >
              <span className="material-symbols" aria-hidden="true">
                {running ? "progress_activity" : "play_arrow"}
              </span>
              {running ? "Running fixture…" : "Run Mock Test"}
            </button>
          )}
        </div>

        {mockUnavailableReason ? (
          <div className="tio-unavailable-box" role="status">
            <div className="tio-unavailable-main">
              <span className="material-symbols" aria-hidden="true">block</span>
              <div>
                <b>Mock execution is unavailable</b>
                <p>{mockUnavailableReason}</p>
              </div>
            </div>
            <Link
              className="secondary-button"
              href={!activeVersion ? `/projects/${project.id}` : `/projects/${project.id}/configure`}
            >
              {!activeVersion ? "Go to Overview" : "Open Configure"}
            </Link>
          </div>
        ) : (
          <>
            {/* Fixture Configuration Controls */}
            <div className="tio-controls-grid">
              <div className="tio-field">
                <label htmlFor="tio-operation">Operation (Version {activeVersionNumber})</label>
                <select
                  id="tio-operation"
                  value={selectedOperation?.id ?? ""}
                  onChange={(event) => setSelectedOpId(event.target.value)}
                >
                  {availableOperations.map((op) => (
                    <option key={op.id} value={op.id}>
                      {op.method.toUpperCase()} {op.path}{op.summary ? ` — ${op.summary}` : ""}
                    </option>
                  ))}
                </select>
              </div>

              <div className="tio-field">
                <label htmlFor="tio-scenario">Fixture scenario</label>
                <select
                  id="tio-scenario"
                  value={scenario}
                  onChange={(event) => setScenario(event.target.value as MockTestScenario)}
                >
                  {SCENARIO_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
                <small>{SCENARIO_OPTIONS.find((s) => s.value === scenario)?.hint}</small>
              </div>
            </div>

            {specParams.length > 0 && (
              <div className="tio-params-box">
                <div className="tio-sub-label">Sample parameters (path &amp; query only — no real credentials)</div>
                <div className="tio-params-grid">
                  {specParams.map((param) => (
                    <div key={`${param.in}:${param.name}`} className="tio-field">
                      <label htmlFor={`tio-param-${param.name}`}>
                        <code>{param.name}</code>{" "}
                        <span className="tio-param-meta">
                          ({param.in}{param.required ? " · required" : ""})
                        </span>
                      </label>
                      <input
                        id={`tio-param-${param.name}`}
                        type="text"
                        value={paramValues[param.name] ?? ""}
                        placeholder={param.defaultValue || `sample_${param.name}`}
                        onChange={(event) =>
                          setParamValues((prev) => ({ ...prev, [param.name]: event.target.value }))
                        }
                      />
                    </div>
                  ))}
                </div>
              </div>
            )}

            {scenario === "custom_json" && (
              <div className="tio-field">
                <div className="tio-label-row">
                  <label htmlFor="tio-custom-json">Custom fixture JSON payload</label>
                  <button
                    type="button"
                    className="cw-link-btn"
                    onClick={() => setCustomJson('{\n  "id": "sample_01",\n  "name": "Ada Lovelace"\n}')}
                  >
                    Load sample template
                  </button>
                </div>
                <textarea
                  id="tio-custom-json"
                  className="tio-json-input"
                  rows={5}
                  value={customJson}
                  onChange={(event) => setCustomJson(event.target.value)}
                  spellCheck={false}
                />
              </div>
            )}

            {/* Output / Progress / Request-Response Box */}
            <div className="tio-output-box" id="mock-output-box">
              {!displayedRun && !running ? (
                <pre className="tio-empty-pre">
                  <code>
                    {`Click "Run Mock Test" to simulate ${selectedOperation?.method.toUpperCase() ?? "GET"} ${selectedOperation?.path ?? "/"} against local fixture data.\n${authPreviewLabel(project.sourceSpecification)}\nNo live network call will be made and generated Python is not executed.`}
                  </code>
                </pre>
              ) : running ? (
                <div className="tio-running-state" role="status">
                  <span className="material-symbols" aria-hidden="true">progress_activity</span>
                  <span>Evaluating local fixture for {selectedOperation?.method.toUpperCase()} {selectedOperation?.path}…</span>
                </div>
              ) : displayedRun ? (
                <div className="tio-result-wrap">
                  <div className="tio-result-top">
                    <div className="tio-result-status">
                      <span className={`tio-code-pill is-${displayedRun.status}`}>
                        {displayedRun.statusCode} {displayedRun.statusText}
                      </span>
                      <span className="tio-sim-tag">Simulated fixture · {displayedRun.durationMs}ms</span>
                      <span className="tio-result-meta">
                        Version {displayedRun.versionNumber} · {scenarioLabel(displayedRun.scenario)}
                      </span>
                    </div>
                    <span className="tio-result-time">{new Date(displayedRun.createdAt).toLocaleTimeString()}</span>
                  </div>

                  <p className="tio-result-summary">{displayedRun.summary}</p>

                  {/* Progress Steps */}
                  <div className="tio-steps" aria-label="Mock test steps">
                    {displayedRun.steps.map((step, index) => (
                      <div key={step.name} className={`tio-step is-${step.status}`}>
                        <span className="material-symbols" aria-hidden="true">
                          {step.status === "passed"
                            ? "check_circle"
                            : step.status === "warning"
                              ? "warning"
                              : step.status === "failed"
                                ? "error"
                                : "remove_circle_outline"}
                        </span>
                        <div>
                          <b>{index + 1}. {step.name}</b>
                          <small>{step.detail}</small>
                        </div>
                      </div>
                    ))}
                  </div>

                  {/* Structured Request / Response */}
                  <div className="tio-rr-grid">
                    <div className="tio-rr-panel">
                      <div className="tio-rr-head">
                        <b>Simulated Request</b>
                        <span>No network call</span>
                      </div>
                      <pre className="tio-rr-pre">
                        <code>
                          {`${displayedRun.request.method} ${displayedRun.request.url}\nDocumented server (unused): ${displayedRun.request.documented_server}\nPackage folder: ${displayedRun.request.package_hint}\nHeaders:\n${
                            Object.keys(displayedRun.request.headers).length
                              ? Object.entries(displayedRun.request.headers)
                                  .map(([k, v]) => `  ${k}: ${v}`)
                                  .join("\n")
                              : "  (No auth scheme documented)"
                          }`}
                        </code>
                      </pre>
                    </div>

                    <div className="tio-rr-panel">
                      <div className="tio-rr-head">
                        <b>Simulated Response Body</b>
                        <span>Fixture JSON</span>
                      </div>
                      <pre className="tio-rr-pre">
                        <code>{JSON.stringify(displayedRun.response.body, null, 2)}</code>
                      </pre>
                    </div>
                  </div>

                  {displayedRun.issues.length > 0 && (
                    <div className="tio-issues-box" aria-label="Fixture test issues">
                      <div className="tio-sub-label">Findings ({displayedRun.issues.length})</div>
                      {displayedRun.issues.map((issue, idx) => (
                        <div key={`${issue.code}-${idx}`} className={`tio-issue-row is-${issue.severity}`}>
                          <span className="material-symbols" aria-hidden="true">
                            {issue.severity === "error" ? "error" : "warning"}
                          </span>
                          <div>
                            <b>{issue.code}</b> <code>{issue.path}</code>
                            <p>{issue.message}</p>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ) : null}
            </div>
          </>
        )}
      </section>

      {/* Truthfully Disabled / Unavailable MVP Capabilities */}
      <section className="tio-caps-card" aria-label="Unavailable testing modes">
        <div className="tio-cap-disabled">
          <span className="material-symbols" aria-hidden="true">cloud_off</span>
          <div>
            <b>Live provider API requests</b>
            <p>Disabled in MVP. This builder never connects to external APIs or collects live credentials/OAuth tokens.</p>
          </div>
          <span className="tio-unavail-pill">Unavailable</span>
        </div>
        <div className="tio-cap-disabled">
          <span className="material-symbols" aria-hidden="true">terminal</span>
          <div>
            <b>Generated Python execution</b>
            <p>Disabled in MVP. Download the ZIP to run your generated client locally with your own environment variables.</p>
          </div>
          <span className="tio-unavail-pill">Unavailable</span>
        </div>
      </section>

      {/* Version-Scoped Test History */}
      {activeVersion && (
        <section className="tio-card" aria-label="Test history for active version">
          <div className="tio-history-head">
            <div>
              <h2>Test history · Version {activeVersionNumber}</h2>
              <p>Saved locally in this browser and scoped strictly to Version {activeVersionNumber}.</p>
            </div>
            {versionHistory.length > 0 && (
              <button
                type="button"
                className="secondary-button tio-clear-btn"
                disabled={clearingHistory}
                onClick={handleClearHistory}
              >
                {clearingHistory ? "Clearing…" : "Clear version history"}
              </button>
            )}
          </div>

          {versionHistory.length === 0 ? (
            <div className="tio-history-empty">
              No simulated fixture tests have been run for Version {activeVersionNumber} yet.
            </div>
          ) : (
            <div className="tio-history-list">
              {versionHistory.map((run) => (
                <button
                  key={run.id}
                  type="button"
                  className={`tio-history-row${run.id === displayedRun?.id ? " active" : ""}`}
                  onClick={() => setSelectedRunId(run.id)}
                >
                  <div className="tio-history-left">
                    <span className={`tio-code-pill is-${run.status}`}>{run.statusCode}</span>
                    <code>{run.method} {run.path}</code>
                    <span className="tio-history-scenario">{scenarioLabel(run.scenario)}</span>
                  </div>
                  <div className="tio-history-right">
                    <span className={`tio-status-pill ${statusPillInfo(run.status).tone}`}>
                      {statusPillInfo(run.status).label}
                    </span>
                    <small>{new Date(run.createdAt).toLocaleTimeString()}</small>
                  </div>
                </button>
              ))}
            </div>
          )}
        </section>
      )}
    </div>
  );
}
