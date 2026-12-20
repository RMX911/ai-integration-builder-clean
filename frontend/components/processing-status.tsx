"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import {
  getProject,
  normalizeGenerationOptions,
  type StoredProject,
} from "@/lib/project-store";
import { downloadGenerationZip } from "@/lib/generation-actions";
import { latestValidationForVersion } from "@/lib/validation-actions";
import { mockTestsForVersion } from "@/lib/mock-test-actions";

type CatalogueOperation = {
  id: string;
  method: string;
  path: string;
};

type Catalogue = {
  api?: { title?: string | null; version?: string | null };
  security_schemes?: Array<{ name?: string; type?: string }>;
  operations?: CatalogueOperation[];
};

type StepStatus = "completed" | "in_progress" | "failed" | "pending" | "unavailable";

function authSummary(catalogue: Catalogue | null): string {
  if (!catalogue) return "Pending upload";
  const schemes = catalogue.security_schemes ?? [];
  if (!schemes.length) return "None documented";
  const labels = [...new Set(schemes.map((s) => s.type || s.name || "Auth").filter(Boolean))];
  return `Scaffolded (${labels.join(", ")})`;
}

function headerStatus(project: StoredProject): {
  label: string;
  icon: string;
  tone: "ready" | "processing" | "failed" | "pending" | "idle";
  heading: string;
} {
  if (project.processingStatus === "processing") {
    return {
      label: "Processing",
      icon: "sync",
      tone: "processing",
      heading: "Request in progress",
    };
  }
  if (project.processingStatus === "failed" || project.stage === "failed" || project.generationError) {
    return {
      label: "Failed",
      icon: "error",
      tone: "failed",
      heading: "Processing failed — action required",
    };
  }
  if (project.generationVersions.length > 0) {
    return {
      label: "Ready",
      icon: "check_circle",
      tone: "ready",
      heading: "Local processing complete",
    };
  }
  if (project.catalogue) {
    return {
      label: "Pending generation",
      icon: "schedule",
      tone: "pending",
      heading: "Specification parsed — ready to generate",
    };
  }
  return {
    label: "Not started",
    icon: "schedule",
    tone: "idle",
    heading: "Waiting for OpenAPI specification",
  };
}

function badgeLabel(status: StepStatus): string {
  if (status === "completed") return "Completed";
  if (status === "in_progress") return "In progress";
  if (status === "failed") return "Failed";
  if (status === "unavailable") return "Unavailable";
  return "Not run";
}

function badgeIcon(status: StepStatus): string {
  if (status === "completed") return "check_circle";
  if (status === "in_progress") return "sync";
  if (status === "failed") return "error";
  if (status === "unavailable") return "block";
  return "schedule";
}

export default function ProcessingStatus({ projectId }: { projectId: string }) {
  const [project, setProject] = useState<StoredProject | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [downloadBusy, setDownloadBusy] = useState(false);

  useEffect(() => {
    let active = true;
    getProject(projectId)
      .then((value) => {
        if (active) setProject(value);
      })
      .catch((reason) => {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load project processing status.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [projectId]);

  const versions = project?.generationVersions ?? [];
  const latestVersion = versions.at(-1) ?? null;
  const latestVersionNumber = versions.length;
  const catalogue = (project?.catalogue as Catalogue | null) ?? null;
  const latestValidation = useMemo(
    () => latestValidationForVersion(project, latestVersion?.id),
    [project, latestVersion?.id],
  );
  const latestMockRuns = useMemo(
    () => mockTestsForVersion(project, latestVersion?.id),
    [project, latestVersion?.id],
  );

  async function refreshStatus() {
    setError("");
    try {
      const value = await getProject(projectId);
      setProject(value);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not refresh status from local storage.");
    }
  }

  async function handleDownloadZip() {
    if (!project || !latestVersion) return;
    setDownloadBusy(true);
    setError("");
    try {
      await downloadGenerationZip(project.name, latestVersion, latestVersionNumber);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "ZIP download failed.");
    } finally {
      setDownloadBusy(false);
    }
  }

  if (loading) return <div className="loading-card" role="status">Loading processing status…</div>;
  if (!project) {
    return (
      <section className="overview-error">
        <h1>Project unavailable</h1>
        <p>{error || "This project is not stored in this browser."}</p>
        <Link href="/projects" className="secondary-button">Back to Projects</Link>
      </section>
    );
  }

  const state = headerStatus(project);
  const discoveredOps = catalogue?.operations ?? [];
  const eligibleGetOps = discoveredOps.filter((op) => op.method.toUpperCase() === "GET");
  const specUploaded = Boolean(project.filename || catalogue);
  const hasGeneration = Boolean(latestVersion);
  const latestOptions = normalizeGenerationOptions(latestVersion?.options ?? project.generationOptions);

  const specStatus: StepStatus = specUploaded ? "completed" : "pending";
  const genStatus: StepStatus =
    project.processingStatus === "processing"
      ? "in_progress"
      : project.processingStatus === "failed" || project.stage === "failed" || project.generationError
        ? "failed"
        : hasGeneration
          ? "completed"
          : "pending";
  const valStatus: StepStatus = !hasGeneration
    ? "unavailable"
    : latestValidation
      ? latestValidation.status === "failed"
        ? "failed"
        : "completed"
      : "pending";
  const mockStatus: StepStatus = !hasGeneration
    ? "unavailable"
    : latestMockRuns.length > 0
      ? "completed"
      : "pending";

  const latestValSummary = latestValidation?.summary ?? null;

  return (
    <div className="ps-page">
      {/* Header matching V6 Screen 08 */}
      <header className="ps-header">
        <div className="ps-header-copy">
          <div className="ps-title-row">
            <h1>{project.name}</h1>
            <span id="ps-status-pill" className={`ps-status-pill is-${state.tone}`} role="status">
              <span className="material-symbols" aria-hidden="true">{state.icon}</span>
              <span>{state.label}</span>
            </span>
          </div>
          <p>
            {catalogue?.api?.title ?? project.filename ?? "No specification uploaded"}
            {catalogue?.api?.version ? ` · v${catalogue.api.version}` : ""}
            {" · Python · Local synchronous workflow (no background queue)"}
          </p>
        </div>

        <div className="ps-header-actions-wrap">
          <div className="ps-header-actions">
            <Link className="secondary-button" href="/projects">
              <span className="material-symbols" aria-hidden="true">arrow_back</span>
              <span>Return to Projects</span>
            </Link>
            <button
              type="button"
              className="secondary-button"
              onClick={refreshStatus}
              title="Re-read persisted status from browser IndexedDB"
            >
              <span className="material-symbols" aria-hidden="true">refresh</span>
              <span>Refresh</span>
            </button>
            <button
              id="ps-download-btn"
              type="button"
              className="primary-button"
              disabled={!hasGeneration || downloadBusy}
              aria-disabled={!hasGeneration || downloadBusy}
              title={!hasGeneration ? "Download available once code generation completes" : undefined}
              onClick={handleDownloadZip}
            >
              <span className="material-symbols" aria-hidden="true">download</span>
              <span>{downloadBusy ? "Preparing ZIP…" : "Download Code"}</span>
            </button>
          </div>
          <span className="ps-download-hint">
            {hasGeneration
              ? `Version ${latestVersionNumber} ready to download (${Object.keys(latestVersion?.files ?? {}).length} files)`
              : "Download available once code generation completes"}
          </span>
        </div>
      </header>

      {error && <div className="error-message ps-error" role="alert">{error}</div>}

      {project.processingStatus === "processing" && (
        <aside className="ps-banner is-info" role="status">
          <span className="material-symbols" aria-hidden="true">info</span>
          <span>
            This project was last recorded as <strong>processing</strong> at{" "}
            {new Date(project.updatedAt).toLocaleString()}. Operations run synchronously in this MVP, so reloading mid-request does not resume a background worker. Check <Link href={`/projects/${project.id}`}>Overview</Link> or retry generation if needed.
          </span>
        </aside>
      )}

      {project.generationError && (
        <aside className="ps-banner is-error" role="alert">
          <span className="material-symbols" aria-hidden="true">error</span>
          <span>
            <strong>Last generation error:</strong> {project.generationError}
          </span>
        </aside>
      )}

      {/* Main Persisted Processing Activity Card matching V6 Screen 08 */}
      <section className="ps-card" aria-label="Persisted processing activity">
        <div className="ps-card-head">
          <h2>{state.heading}</h2>
          <p>
            Steps below reflect only real state stored in this browser&apos;s IndexedDB. Operations run synchronously when triggered — there are no invented progress percentages, background queues, or resumable jobs.
          </p>
        </div>

        <div className="ps-stages">
          {/* Stage 1: Specification Upload & Parsing */}
          <div className="ps-stage-row">
            <div className="ps-stage-left">
              <span className={`material-symbols is-${specStatus}`} aria-hidden="true">
                {badgeIcon(specStatus)}
              </span>
              <div>
                <b>Specification uploaded &amp; parsed</b>
                <small>
                  {specUploaded
                    ? `${project.filename ?? "Uploaded specification"} · ${discoveredOps.length} operation${discoveredOps.length === 1 ? "" : "s"} discovered (${eligibleGetOps.length} eligible GET)`
                    : "No OpenAPI or Swagger file uploaded yet."}
                </small>
              </div>
            </div>
            <div className="ps-stage-right">
              <span className={`ps-badge is-${specStatus}`}>{badgeLabel(specStatus)}</span>
              {specUploaded && <small>{new Date(project.createdAt).toLocaleString()}</small>}
            </div>
          </div>

          {/* Stage 2: Deterministic Code Generation */}
          <div className={`ps-stage-row${genStatus === "in_progress" ? " is-active" : ""}`}>
            <div className="ps-stage-left">
              <span className={`material-symbols is-${genStatus}`} aria-hidden="true">
                {badgeIcon(genStatus)}
              </span>
              <div>
                <b>Deterministic Python code generation</b>
                <small>
                  {genStatus === "in_progress"
                    ? "Generation recorded as currently running (synchronous request)."
                    : genStatus === "failed"
                      ? project.generationError || "Generation failed. Review configuration and retry from Overview."
                      : hasGeneration
                        ? `Version ${latestVersionNumber} snapshot · ${Object.keys(latestVersion?.files ?? {}).length} files · package ${latestOptions.packageName}`
                        : "Not generated yet. Generate a package from Project Overview or Configure."}
                </small>
              </div>
            </div>
            <div className="ps-stage-right">
              <span className={`ps-badge is-${genStatus}`}>{badgeLabel(genStatus)}</span>
              {latestVersion && <small>{new Date(latestVersion.createdAt).toLocaleString()}</small>}
            </div>
          </div>

          {/* Stage 3: Static Validation Checks */}
          <div className="ps-stage-row">
            <div className="ps-stage-left">
              <span className={`material-symbols is-${valStatus}`} aria-hidden="true">
                {badgeIcon(valStatus)}
              </span>
              <div>
                <b>Static code validation checks</b>
                <small>
                  {!hasGeneration
                    ? "Unavailable until a package snapshot is generated."
                    : latestValidation && latestValSummary
                      ? `Version ${latestVersionNumber}: ${latestValSummary.passed} passed · ${latestValSummary.warning} warning${latestValSummary.warning === 1 ? "" : "s"} · ${latestValSummary.failed} failed · ${latestValSummary.not_run} not run`
                      : `Not run for Version ${latestVersionNumber}. Optional — run deterministic checks from Code or Validation Report.`}
                </small>
              </div>
            </div>
            <div className="ps-stage-right">
              <span className={`ps-badge is-${valStatus}`}>{badgeLabel(valStatus)}</span>
              {latestValidation ? (
                <small>{new Date(latestValidation.createdAt).toLocaleString()}</small>
              ) : hasGeneration ? (
                <Link className="ps-row-link" href={`/projects/${project.id}/validation?version=${latestVersion!.id}`}>
                  Run checks
                </Link>
              ) : null}
            </div>
          </div>

          {/* Stage 4: Optional Mock Fixture Testing */}
          <div className="ps-stage-row">
            <div className="ps-stage-left">
              <span className={`material-symbols is-${mockStatus}`} aria-hidden="true">
                {badgeIcon(mockStatus)}
              </span>
              <div>
                <b>Optional fixture mock testing</b>
                <small>
                  {!hasGeneration
                    ? "Unavailable until a package snapshot is generated."
                    : latestMockRuns.length > 0
                      ? `Version ${latestVersionNumber}: ${latestMockRuns.length} simulated fixture run${latestMockRuns.length === 1 ? "" : "s"} saved locally (no live calls).`
                      : `Not run for Version ${latestVersionNumber}. Optional — simulated fixtures only.`}
                </small>
              </div>
            </div>
            <div className="ps-stage-right">
              <span className={`ps-badge is-${mockStatus}`}>{badgeLabel(mockStatus)}</span>
              {latestMockRuns.length > 0 ? (
                <small>{new Date(latestMockRuns[0].createdAt).toLocaleString()}</small>
              ) : hasGeneration ? (
                <Link className="ps-row-link" href={`/projects/${project.id}/try-it-out`}>
                  Open Try It Out
                </Link>
              ) : null}
            </div>
          </div>
        </div>

        {/* Confirmed Findings Grid matching V6 Screen 08 */}
        <div className="ps-findings-box">
          <span className="ps-findings-title">Confirmed findings</span>
          <div className="ps-findings-grid">
            <div className="ps-finding-card">
              <span>Operations</span>
              <b>
                {latestVersion
                  ? `${latestVersion.operationIds?.length ?? 0} of ${discoveredOps.length} included`
                  : specUploaded
                    ? `${discoveredOps.length} discovered (${eligibleGetOps.length} GET)`
                    : "Pending upload"}
              </b>
            </div>
            <div className="ps-finding-card">
              <span>Authentication</span>
              <b>{authSummary(catalogue)}</b>
            </div>
            <div className="ps-finding-card">
              <span>Persisted metadata</span>
              <b>Last updated {new Date(project.updatedAt).toLocaleString()}</b>
              <div className="ps-quick-links">
                <Link href={`/projects/${project.id}`}>Overview</Link>
                {hasGeneration && <Link href={`/projects/${project.id}/code`}>Code</Link>}
                {hasGeneration && <Link href={`/projects/${project.id}/validation?version=${latestVersion!.id}`}>Validation</Link>}
                <Link href={`/projects/${project.id}/configure`}>Configure</Link>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* Truthful Unavailable Background Capabilities */}
      <section className="tio-caps-card" aria-label="Unavailable processing features">
        <div className="tio-cap-disabled">
          <span className="material-symbols" aria-hidden="true">cloud_queue</span>
          <div>
            <b>Background job queue &amp; resumable execution</b>
            <p>Not implemented in this MVP. Leaving during a synchronous request does not continue a queued server job.</p>
          </div>
          <span className="tio-unavail-pill">Unavailable</span>
        </div>
        <div className="tio-cap-disabled">
          <span className="material-symbols" aria-hidden="true">percent</span>
          <div>
            <b>Live progress percentages</b>
            <p>Disabled intentionally. Only persisted completion, failure, and pending states are displayed.</p>
          </div>
          <span className="tio-unavail-pill">Unavailable</span>
        </div>
      </section>

      {/* Recorded Version History */}
      <section className="ps-card ps-versions-card" aria-label="Recorded generation snapshots">
        <div className="ps-versions-head">
          <h2>Recorded generation snapshots ({versions.length})</h2>
          <p>Immutable snapshots stored in this browser&apos;s IndexedDB.</p>
        </div>

        {versions.length === 0 ? (
          <div className="ps-empty-versions">No generated versions recorded yet.</div>
        ) : (
          <div className="ps-versions-list">
            {[...versions].reverse().map((version) => {
              const idx = versions.findIndex((v) => v.id === version.id);
              const num = idx + 1;
              const opts = normalizeGenerationOptions(version.options ?? project.generationOptions);
              return (
                <div key={version.id} className="ps-version-row">
                  <div className="ps-version-left">
                    <b>
                      Version {num}
                      {version.appliedFix ? " · Fix applied" : ""}
                    </b>
                    <small>
                      {Object.keys(version.files).length} files · {version.operationIds?.length ?? 0} ops · package <code>{opts.packageName}</code>
                      {version.sourceDigest ? ` · SHA-256 ${version.sourceDigest.slice(0, 12)}` : ""}
                    </small>
                  </div>
                  <div className="ps-version-right">
                    <small>{new Date(version.createdAt).toLocaleString()}</small>
                    <Link className="ps-row-link" href={`/projects/${project.id}/code?version=${version.id}`}>
                      Open Code
                    </Link>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
