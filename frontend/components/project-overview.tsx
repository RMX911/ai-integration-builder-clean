"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import {
  getProject,
  normalizeGenerationOptions,
  updateProject,
  type StoredProject,
} from "@/lib/project-store";
import { downloadGenerationZip, generateAndStoreVersion } from "@/lib/generation-actions";
import { latestValidationForVersion } from "@/lib/validation-actions";

type CatalogueOperation = { id: string; method: string; path: string; summary: string | null; tags: string[] };
type AuthScheme = { name: string; type: string | null };
type Catalogue = {
  api?: { title?: string | null; version?: string | null };
  auth_schemes?: AuthScheme[];
  operation_count?: number;
  operations?: CatalogueOperation[];
};

function zipArchiveLabel(projectName: string, versionNumber: number): string {
  const safe = (projectName || "integration").replace(/[^A-Za-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "") || "integration";
  return `${safe}-v${versionNumber}.zip`;
}

export default function ProjectOverview({ projectId }: { projectId: string }) {
  const router = useRouter();
  const [project, setProject] = useState<StoredProject | null>(null);
  const [requirement, setRequirement] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [generating, setGenerating] = useState(false);
  const [downloading, setDownloading] = useState(false);

  useEffect(() => {
    let active = true;
    getProject(projectId).then((value) => {
      if (active && value) {
        setProject(value);
        setRequirement(value.requirement ?? "");
      }
    }).catch((reason) => {
      if (active) setError(reason instanceof Error ? reason.message : "Could not load this project from local storage.");
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [projectId]);

  const catalogue = (project?.catalogue ?? null) as Catalogue | null;
  const operations = catalogue?.operations ?? [];
  const discovered = catalogue?.operation_count ?? operations.length;
  const selectedIds = project?.selectedOperationIds ?? [];
  const selectedGetIds = operations
    .filter((operation) => operation.method === "GET" && selectedIds.includes(operation.id))
    .map((operation) => operation.id)
    .sort();
  const latestGeneration = project?.generationVersions.at(-1);
  const latestValidation = latestValidationForVersion(project, latestGeneration?.id);
  const valSummary = latestValidation?.summary ?? null;
  const generatedIds = [...(latestGeneration?.operationIds ?? [])].sort();
  const currentOptions = normalizeGenerationOptions(project?.generationOptions);
  const latestOptions = normalizeGenerationOptions(latestGeneration?.options);
  const optionsMatchLatest =
    currentOptions.includeReadme === latestOptions.includeReadme &&
    currentOptions.includeEnvExample === latestOptions.includeEnvExample &&
    currentOptions.packageName === latestOptions.packageName &&
    currentOptions.timeoutSeconds === latestOptions.timeoutSeconds;
  const requirementMatchesLatest =
    (project?.requirement ?? "").trim() === (latestGeneration?.requirement ?? "").trim();
  const selectionMatchesLatest = Boolean(
    latestGeneration &&
      selectedGetIds.length === generatedIds.length &&
      selectedGetIds.every((id, index) => id === generatedIds[index]) &&
      optionsMatchLatest &&
      requirementMatchesLatest,
  );
  const reqAnalysis = latestGeneration?.requirementAnalysis ?? null;
  const needsSourceRefresh = Boolean(catalogue && !project?.sourceSpecification);
  const versionNumber = project?.generationVersions.length ?? 0;
  const latestFailed = project?.processingStatus === "failed" || Boolean(project?.generationError);
  const generationInProgress = project?.processingStatus === "processing";

  const generatedRows = useMemo(
    () => operations.filter((operation) => latestGeneration?.operationIds?.includes(operation.id)),
    [operations, latestGeneration],
  );
  const configuredRows = useMemo(
    () => operations.filter((operation) => selectedIds.includes(operation.id)),
    [operations, selectedIds],
  );
  const previewRows = latestGeneration ? generatedRows : configuredRows;

  const latestFiles = useMemo(() => Object.keys(latestGeneration?.files ?? {}).sort((a, b) => a.localeCompare(b)), [latestGeneration]);
  const pkgPrefix = latestOptions.packageName;
  const hasPaginationHelper = latestFiles.includes(`${pkgPrefix}/pagination.py`);
  const hasEnvExample = latestFiles.includes(".env.example");
  const hasReadme = latestFiles.includes("README.md");

  const keyFiles = useMemo(() => {
    if (!latestFiles.length) return [];
    const preferred = [
      `${pkgPrefix}/client.py`,
      `${pkgPrefix}/auth.py`,
      `${pkgPrefix}/config.py`,
      `${pkgPrefix}/exceptions.py`,
      `${pkgPrefix}/pagination.py`,
      `${pkgPrefix}/operations/__init__.py`,
      ".env.example",
      "README.md",
      "requirements.txt",
    ];
    const picked = preferred.filter((name) => latestFiles.includes(name));
    return picked.slice(0, 6);
  }, [latestFiles, pkgPrefix]);

  const authSchemes = catalogue?.auth_schemes ?? [];
  const hasDocumentedAuth = authSchemes.length > 0;
  const featurePills = latestGeneration
    ? [
        "API client",
        "Auth scaffolding",
        "Basic error handling",
        ...(hasPaginationHelper ? ["Pagination helper"] : []),
        "Basic logging",
        ...(hasEnvExample && hasReadme ? [".env.example & README"] : hasEnvExample ? [".env.example"] : hasReadme ? ["README.md"] : []),
      ]
    : [];

  async function saveRequirement() {
    setSaving(true); setSaved(false); setError("");
    try {
      const updated = await updateProject(projectId, { requirement });
      if (!updated) throw new Error("This project is no longer available in this browser.");
      setProject(updated); setSaved(true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not save the requirement.");
    } finally { setSaving(false); }
  }

  async function generatePackage() {
    setGenerating(true); setActionError("");
    try {
      await generateAndStoreVersion(projectId);
      router.push(`/projects/${projectId}/code`);
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : "Package generation failed.";
      setActionError(message);
      const current = await getProject(projectId).catch(() => null);
      if (current) setProject(current);
    } finally { setGenerating(false); }
  }

  async function downloadLatest() {
    if (!project || !latestGeneration) return;
    setDownloading(true); setActionError("");
    try {
      await downloadGenerationZip(project.name, latestGeneration, versionNumber);
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : "ZIP download failed.");
    } finally { setDownloading(false); }
  }

  if (loading) return <div className="loading-card" role="status">Loading project overview…</div>;
  if (!project) {
    return (
      <section className="overview-error">
        <h1>Project unavailable</h1>
        <p>{error || "This project is not stored in this browser."}</p>
        <Link href="/projects" className="secondary-button">Back to Projects</Link>
      </section>
    );
  }

  const statusPill = latestGeneration
    ? { label: "Generated", icon: "check_circle", tone: "is-generated" }
    : generationInProgress
      ? { label: "Generating", icon: "progress_activity", tone: "is-progress" }
      : latestFailed
        ? { label: "Needs attention", icon: "warning", tone: "is-warning" }
        : { label: "Not generated", icon: "pending", tone: "is-draft" };

  return (
    <div className="v6-ov-page">
      {/* Project Header matching V6 Screen 03 */}
      <section className="v6-ov-header">
        <div className="v6-ov-header-copy">
          <div className="v6-ov-title-row">
            <h1>{project.name}</h1>
            <span className={`v6-ov-status-pill ${statusPill.tone}`} role="status">
              <span className="material-symbols" aria-hidden="true">{statusPill.icon}</span>
              {statusPill.label}
            </span>
          </div>
          <p className="v6-ov-subtitle">
            {catalogue?.api?.title ?? project.filename ?? "API documentation not uploaded"}
            {catalogue?.api?.version ? ` · v${catalogue.api.version}` : ""}
            {" · Python · "}
            {latestGeneration
              ? `${generatedIds.length} of ${discovered} operations included · Version ${versionNumber}`
              : `${selectedGetIds.length} of ${discovered} operations selected`}
            {latestGeneration ? ` · Updated ${new Date(latestGeneration.createdAt).toLocaleDateString()}` : ""}
          </p>
        </div>

        <div className="v6-ov-actions">
          {latestGeneration ? (
            <>
              <Link className="secondary-button" href={`/projects/${project.id}/code`}>
                <span className="material-symbols" aria-hidden="true">code</span>
                Inspect Code
              </Link>
              {!selectionMatchesLatest && (
                <button className="secondary-button" type="button" onClick={downloadLatest} disabled={downloading}>
                  <span className="material-symbols" aria-hidden="true">download</span>
                  {downloading ? "Preparing ZIP…" : "Download Code"}
                </button>
              )}
              {selectionMatchesLatest ? (
                <button className="primary-button" type="button" onClick={downloadLatest} disabled={downloading}>
                  <span className="material-symbols" aria-hidden="true">download</span>
                  {downloading ? "Preparing ZIP…" : "Download Code"}
                </button>
              ) : (
                <button
                  className="primary-button"
                  type="button"
                  onClick={generatePackage}
                  disabled={generating || generationInProgress || selectedGetIds.length === 0 || needsSourceRefresh}
                  title={selectedGetIds.length === 0 ? "Select at least one eligible GET operation in Configure" : undefined}
                >
                  <span className="material-symbols" aria-hidden="true">{generating ? "progress_activity" : "auto_awesome"}</span>
                  {generating ? "Generating…" : "Generate updated package"}
                </button>
              )}
            </>
          ) : needsSourceRefresh ? (
            <Link className="primary-button" href={`/projects/${project.id}/configure`}>
              <span className="material-symbols" aria-hidden="true">upload_file</span>
              Replace OpenAPI specification
            </Link>
          ) : (
            <button
              className="primary-button"
              type="button"
              onClick={generatePackage}
              disabled={generating || generationInProgress || selectedGetIds.length === 0}
              title={selectedGetIds.length === 0 ? "No eligible GET operations are available to generate" : undefined}
            >
              <span className="material-symbols" aria-hidden="true">{generating || generationInProgress ? "progress_activity" : "auto_awesome"}</span>
              {generating || generationInProgress ? "Generating package…" : latestFailed ? "Retry generation" : "Generate package"}
            </button>
          )}
        </div>
      </section>

      {/* Error / Config-drift disclosure banner */}
      {(actionError || project.generationError) && (
        <div className="v6-ov-banner is-error" role="alert">
          <span className="material-symbols" aria-hidden="true">error</span>
          <div>
            <b>Generation error</b>
            <p>{actionError || project.generationError}</p>
          </div>
        </div>
      )}

      {latestGeneration && !selectionMatchesLatest && (
        <div className="v6-ov-banner is-warn" role="status">
          <span className="material-symbols" aria-hidden="true">info</span>
          <div>
            <b>Configuration differs from Version {versionNumber}</b>
            <p>
              Version {versionNumber} remains available with {generatedIds.length} operation{generatedIds.length === 1 ? "" : "s"}. Generate an updated package to apply your current configuration ({selectedGetIds.length} eligible GET operation{selectedGetIds.length === 1 ? "" : "s"} selected).
            </p>
          </div>
          <Link className="secondary-button" href={`/projects/${project.id}/configure`}>Review in Configure</Link>
        </div>
      )}

      {/* V6 12-Column Overview Grid */}
      <div className="v6-ov-grid">
        {/* Left Column (7 cols): Readiness Summary + Generated Capabilities */}
        <div className="v6-ov-left">
          <section aria-label="Readiness summary" className="v6-ov-card">
            <div className="v6-ov-card-head">
              <h2>Readiness Summary</h2>
              <span className="v6-ov-mono-meta">
                {latestGeneration ? `${latestFiles.length} files · ${zipArchiveLabel(project.name, versionNumber)}` : "Not generated yet"}
              </span>
            </div>

            <div className="v6-ov-metrics">
              <div className="v6-ov-metric">
                <span className="v6-ov-metric-label">Download</span>
                <b className={latestGeneration ? "is-green" : "is-muted"}>
                  {latestGeneration ? "Available now" : "Pending generation"}
                </b>
                <small>{latestGeneration ? "No extra steps required" : needsSourceRefresh ? "Re-upload spec first" : "Generate initial package"}</small>
              </div>

              <div className="v6-ov-metric">
                <span className="v6-ov-metric-label">Code Health</span>
                {latestValidation && valSummary ? (
                  <b className={valSummary.failed > 0 ? "is-error" : valSummary.warning > 0 ? "is-warn" : "is-green"}>
                    {valSummary.failed > 0
                      ? `${valSummary.failed} failed · ${valSummary.warning} warn`
                      : `${valSummary.passed} passed · ${valSummary.warning} warn`}
                  </b>
                ) : (
                  <b className="is-muted">Not run</b>
                )}
                {latestGeneration ? (
                  <Link
                    className="v6-ov-metric-link"
                    href={`/projects/${project.id}/validation?version=${latestGeneration.id}`}
                  >
                    {latestValidation ? "Review checks" : "Run checks"}
                  </Link>
                ) : (
                  <small>Generate a package first</small>
                )}
              </div>

              <div className="v6-ov-metric">
                <span className="v6-ov-metric-label">Authentication</span>
                <b className={hasDocumentedAuth ? "is-indigo" : "is-muted"}>
                  {hasDocumentedAuth ? "Scaffolded" : "None documented"}
                </b>
                <small>
                  {hasDocumentedAuth
                    ? `${authSchemes.length} scheme${authSchemes.length === 1 ? "" : "s"} · add env vars`
                    : "No security schemes in spec"}
                </small>
              </div>
            </div>
          </section>

          <section aria-labelledby="what-generated-heading" className="v6-ov-card v6-ov-card-lg">
            <div className="v6-ov-card-head">
              <h2 id="what-generated-heading">Generated Capabilities</h2>
              <Link className="v6-ov-link" href={`/projects/${project.id}/code`}>Open in Code</Link>
            </div>

            <p className="v6-ov-copy">
              {latestGeneration
                ? `Standalone deterministic Python client (package ${pkgPrefix}) for your ${generatedIds.length} included read-only GET operation${generatedIds.length === 1 ? "" : "s"} in Version ${versionNumber}${hasDocumentedAuth ? " with environment-based authentication scaffolding" : ""}.`
                : needsSourceRefresh
                  ? "This project predates source-specification storage. Replace the OpenAPI specification once in Configure to generate a Python package."
                  : catalogue
                    ? `${selectedGetIds.length} of ${operations.filter((operation) => operation.method === "GET").length} eligible read-only GET operations are selected for the initial Python package.`
                    : "Upload an OpenAPI or Swagger specification to discover documented operations."}
            </p>

            <div className="v6-ov-subblock">
              <span className="v6-ov-sublabel">Included code features</span>
              {latestGeneration ? (
                <div className="v6-ov-feature-chips">
                  {featurePills.map((label) => (
                    <span key={label} className="v6-ov-feature-chip">{label}</span>
                  ))}
                </div>
              ) : (
                <p className="v6-ov-empty-note">Features will appear after the first package is generated.</p>
              )}
            </div>

            <div className="v6-ov-subblock">
              <span className="v6-ov-sublabel">Key generated files</span>
              {keyFiles.length ? (
                <div className="v6-ov-files-grid">
                  {keyFiles.map((filePath) => (
                    <code key={filePath} className="v6-ov-file-chip" title={filePath}>{filePath}</code>
                  ))}
                </div>
              ) : (
                <p className="v6-ov-empty-note">No files generated yet.</p>
              )}
            </div>
          </section>
        </div>

        {/* Right Column (5 cols): Selected API Operations Summary */}
        <aside aria-labelledby="discovery-heading" className="v6-ov-card v6-ov-card-lg v6-ov-right">
          <div className="v6-ov-card-head">
            <h2 id="discovery-heading">Selected API Operations</h2>
            <span className="v6-ov-ratio">
              {latestGeneration ? `${generatedIds.length} of ${discovered}` : `${selectedGetIds.length} of ${discovered}`}
            </span>
          </div>

          <p className="v6-ov-aside-copy">
            {discovered} operation{discovered === 1 ? "" : "s"} discovered from{" "}
            {project.filename ?? "the uploaded specification"}.{" "}
            {latestGeneration
              ? `${generatedIds.length} included in Version ${versionNumber}; ${selectedGetIds.length} eligible GET configured.`
              : `${selectedGetIds.length} eligible GET operation${selectedGetIds.length === 1 ? "" : "s"} selected.`}
          </p>

          <div className="v6-ov-ops-box">
            <div className="v6-ov-ops-head">
              <span>Operation</span>
              <span>Method</span>
            </div>
            {previewRows.length ? (
              <>
                {previewRows.slice(0, 6).map((operation) => (
                  <div key={operation.id} className="v6-ov-op-row">
                    <div className="v6-ov-op-meta">
                      <span className="v6-ov-op-summary">{operation.summary || "Summary not documented"}</span>
                      <code>{operation.path}</code>
                    </div>
                    <span className={`cfg-method-badge${operation.method === "GET" ? " is-get" : ""}`}>
                      {operation.method}
                    </span>
                  </div>
                ))}
                {previewRows.length > 6 && (
                  <div className="v6-ov-ops-more">
                    +{previewRows.length - 6} more operation{previewRows.length - 6 === 1 ? "" : "s"}
                  </div>
                )}
              </>
            ) : (
              <div className="v6-ov-ops-empty">
                {latestGeneration
                  ? "Operation details from this generation are not present in the current specification."
                  : "No operations selected yet."}
              </div>
            )}
          </div>

          <Link className="v6-ov-browse-btn" href={`/projects/${project.id}/configure`}>
            <span>Browse &amp; filter all {discovered} operations in Configure</span>
            <span className="material-symbols" aria-hidden="true">arrow_forward</span>
          </Link>

          <div className="v6-ov-req-section">
            <label htmlFor="overview-requirement">Original requirement</label>
            <textarea
              id="overview-requirement"
              rows={3}
              value={requirement}
              onChange={(event) => {
                setRequirement(event.target.value);
                setSaved(false);
              }}
              placeholder="Describe the data you need and how you expect to use it. Leave blank if you are still deciding."
            />
            {error && <p className="error-message" role="alert">{error}</p>}
            <div className="v6-ov-req-footer">
              <span>
                {saved
                  ? "Saved to this browser — regenerate to apply changes to code"
                  : "Interpreted by Gemini when configured (deterministic fallback); Python code is generated deterministically."}
              </span>
              <button className="secondary-button v6-ov-save-btn" type="button" onClick={saveRequirement} disabled={saving}>
                {saving ? "Saving…" : "Save requirement"}
              </button>
            </div>
            {reqAnalysis && (() => {
              const usedGemini = reqAnalysis.interpreter === "gemini";
              const missingExtra = (reqAnalysis.missing_information ?? []).filter(
                (item) => item && !reqAnalysis.unfulfilled_notes.includes(item),
              );
              const rejectedOpCount = reqAnalysis.rejected_invalid_operations?.length ?? 0;
              const rejectedParamCount = reqAnalysis.rejected_invalid_parameters?.length ?? 0;
              return (
                <div className={`v6-ov-req-analysis is-${reqAnalysis.status}`} role="status">
                  <div className="v6-ov-req-analysis-head">
                    <b>
                      Requirement analysis ({reqAnalysis.status === "fulfilled"
                        ? "Fulfilled"
                        : reqAnalysis.status === "partial"
                          ? "Partially fulfilled"
                          : "Not fulfillable from spec"})
                    </b>
                    <div className="v6-ov-req-badges">
                      <span
                        className={`v6-ov-req-source ${usedGemini ? "is-gemini" : "is-fallback"}`}
                        title={reqAnalysis.fallback_reason || undefined}
                      >
                        {usedGemini
                          ? `Gemini · ${reqAnalysis.interpreter_model || "gemini-3.5-flash-lite"}`
                          : "Deterministic fallback"}
                      </span>
                      {usedGemini && reqAnalysis.confidence && (
                        <span className="v6-ov-req-confidence">
                          Confidence: {reqAnalysis.confidence}
                        </span>
                      )}
                    </div>
                  </div>
                  {!usedGemini && reqAnalysis.fallback_reason && (
                    <small className="v6-ov-req-meta">{reqAnalysis.fallback_reason}</small>
                  )}
                  {reqAnalysis.helper_module && (
                    <small className="v6-ov-req-meta">
                      Helper:{" "}
                      <Link
                        href={`/projects/${project.id}/code?version=${latestGeneration!.id}&file=${encodeURIComponent(reqAnalysis.helper_module)}`}
                      >
                        Open {reqAnalysis.helper_module}
                      </Link>
                    </small>
                  )}
                  {reqAnalysis.matched_selected_operations.length > 0 && (
                    <small>
                      Matched: {reqAnalysis.matched_selected_operations.map((m) => `${m.method} ${m.path}`).join(", ")}
                    </small>
                  )}
                  {reqAnalysis.filters && reqAnalysis.filters.length > 0 && (
                    <small>
                      Filters: {reqAnalysis.filters.map((f) => `${f.name} (${f.in})`).join(", ")}
                    </small>
                  )}
                  {(rejectedOpCount > 0 || rejectedParamCount > 0) && (
                    <small className="v6-ov-req-meta">
                      Rejected unverified AI suggestions: {rejectedOpCount} operation(s), {rejectedParamCount} parameter(s).
                    </small>
                  )}
                  {reqAnalysis.unfulfilled_notes.length > 0 && (
                    <ul>
                      {reqAnalysis.unfulfilled_notes.map((note, idx) => (
                        <li key={idx}>{note}</li>
                      ))}
                    </ul>
                  )}
                  {missingExtra.length > 0 && (
                    <ul>
                      {missingExtra.map((item, idx) => (
                        <li key={`missing-${idx}`}>Missing info: {item}</li>
                      ))}
                    </ul>
                  )}
                </div>
              );
            })()}
          </div>
        </aside>
      </div>
    </div>
  );
}
