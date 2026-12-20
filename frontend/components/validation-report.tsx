"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import {
  getProject,
  type StoredProject,
  type ValidationCheck,
  type ValidationIssue,
} from "@/lib/project-store";
import { downloadGenerationZip } from "@/lib/generation-actions";
import {
  applyProposedFixAndRevalidate,
  latestValidationForVersion,
  runAndStoreValidation,
} from "@/lib/validation-actions";

const CATEGORY_ORDER = [
  "Code Quality & Types",
  "Security, Provenance & Policy",
  "Tests",
];

function statusIcon(status: string): string {
  if (status === "failed" || status === "error") return "error";
  if (status === "warning") return "warning";
  if (status === "passed") return "check_circle";
  return "schedule";
}

function statusLabel(status: string): string {
  if (status === "failed" || status === "error") return "Failed";
  if (status === "warning") return "Needs attention";
  if (status === "passed") return "Passed";
  return "Not run";
}

export default function ValidationReport({
  projectId,
  initialVersionId = null,
}: {
  projectId: string;
  initialVersionId?: string | null;
}) {
  const [project, setProject] = useState<StoredProject | null>(null);
  const [activeVersionId, setActiveVersionId] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [running, setRunning] = useState(false);
  const [applyingFixId, setApplyingFixId] = useState<string | null>(null);
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [dismissedFixes, setDismissedFixes] = useState<Set<string>>(new Set());
  const [actionBanner, setActionBanner] = useState<{ tone: "success" | "warn" | "error"; text: string } | null>(null);

  useEffect(() => {
    let active = true;
    getProject(projectId)
      .then((value) => {
        if (!active) return;
        setProject(value);
        const versions = value?.generationVersions ?? [];
        const matched = initialVersionId ? versions.find((v) => v.id === initialVersionId) : null;
        const chosen = matched ?? versions.at(-1);
        if (chosen) setActiveVersionId(chosen.id);
      })
      .catch((reason) => {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load project validation data.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [projectId, initialVersionId]);

  const versions = project?.generationVersions ?? [];
  const activeVersionIndex = versions.findIndex((version) => version.id === activeVersionId);
  const activeVersionNumber = activeVersionIndex >= 0 ? activeVersionIndex + 1 : versions.length;
  const activeVersion = (activeVersionIndex >= 0 ? versions[activeVersionIndex] : versions.at(-1)) ?? null;
  const record = latestValidationForVersion(project, activeVersion?.id);
  const checks: ValidationCheck[] = record?.checks ?? [];
  const resolvedFixes = record?.resolvedFixes ?? [];
  const summary = record?.summary ?? null;

  const groupedChecks = useMemo(() => {
    const groups = new Map<string, ValidationCheck[]>();
    for (const cat of CATEGORY_ORDER) groups.set(cat, []);
    for (const check of checks) {
      const list = groups.get(check.category) ?? [];
      list.push(check);
      groups.set(check.category, list);
    }
    return [...groups.entries()].filter(([, list]) => list.length > 0);
  }, [checks]);

  async function handleRunChecks() {
    if (!activeVersion) return;
    setRunning(true);
    setError("");
    setActionBanner(null);
    try {
      const result = await runAndStoreValidation(projectId, activeVersion.id);
      setProject(result.project);
      const s = result.record.summary;
      if (s) {
        setActionBanner({
          tone: s.failed > 0 ? "error" : s.warning > 0 ? "warn" : "success",
          text: `Checks run for Version ${activeVersionNumber}: ${s.passed} passed, ${s.warning} warning${s.warning === 1 ? "" : "s"}, ${s.failed} failed. ${s.not_run} check${s.not_run === 1 ? " remains" : "s remain"} Not run.`,
        });
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not run static validation checks.");
    } finally {
      setRunning(false);
    }
  }

  async function handleApplyFix(issue: ValidationIssue) {
    if (!activeVersion || !issue.proposed_fix) return;
    const fix = issue.proposed_fix;
    const previousNumber = activeVersionNumber;
    setApplyingFixId(fix.id);
    setError("");
    setActionBanner(null);
    try {
      const result = await applyProposedFixAndRevalidate(projectId, activeVersion.id, fix.id, fix.file);
      setProject(result.project);
      setActiveVersionId(result.version.id);
      const newNumber = result.project.generationVersions.length;
      const s = result.record.summary;
      setActionBanner({
        tone: s && s.failed > 0 ? "error" : s && s.warning > 0 ? "warn" : "success",
        text: `Fix applied to ${fix.file} in new Version ${newNumber} (Version ${previousNumber} preserved unchanged) and checks re-run${s ? `: ${s.passed} passed, ${s.warning} warning${s.warning === 1 ? "" : "s"}, ${s.failed} failed` : ""}.`,
      });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not apply the proposed fix.");
    } finally {
      setApplyingFixId(null);
    }
  }

  async function handleDownloadZip() {
    if (!activeVersion) return;
    setDownloadBusy(true);
    setError("");
    try {
      await downloadGenerationZip(project?.name ?? "integration", activeVersion, activeVersionNumber);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "ZIP download failed.");
    } finally {
      setDownloadBusy(false);
    }
  }

  if (loading) return <div className="loading-card" role="status">Loading validation report…</div>;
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
    <div className="vr-page">
      <header className="vr-header">
        <div className="vr-header-copy">
          <Link
            className="vr-back-link"
            href={activeVersion ? `/projects/${project.id}/code?version=${activeVersion.id}` : `/projects/${project.id}/code`}
          >
            <span className="material-symbols" aria-hidden="true">arrow_back</span>
            <span>Back to Code</span>
          </Link>
          <h1>Detailed Code Checks &amp; Remediation</h1>
          <p>
            Deterministic static checks on generated Python. Non-critical warnings do not block downloading, and proposed fixes are never applied silently.
          </p>
        </div>

        <div className="vr-header-actions">
          {versions.length > 0 && (
            <label className="cw-version-label">
              <span>Version</span>
              <select
                aria-label="Validation version"
                value={activeVersion?.id ?? ""}
                onChange={(event) => {
                  setActiveVersionId(event.target.value);
                  setActionBanner(null);
                  setDismissedFixes(new Set());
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
            id="rerun-checks-btn"
            type="button"
            className="secondary-button"
            disabled={!activeVersion || running || Boolean(applyingFixId)}
            onClick={handleRunChecks}
          >
            <span className="material-symbols" aria-hidden="true">refresh</span>
            {running ? "Running checks…" : record ? "Re-run checks" : "Run checks"}
          </button>
          <button
            type="button"
            className="primary-button"
            disabled={!activeVersion || downloadBusy}
            onClick={handleDownloadZip}
          >
            <span className="material-symbols" aria-hidden="true">download</span>
            {downloadBusy ? "Preparing ZIP…" : "Download Code (ZIP)"}
          </button>
        </div>
      </header>

      {error && <div className="error-message vr-error" role="alert">{error}</div>}

      {!activeVersion ? (
        <section className="vr-empty-card">
          <span className="material-symbols" aria-hidden="true">fact_check</span>
          <h2>No generated package yet</h2>
          <p>Generate a Python package first before running static validation checks.</p>
          <Link className="primary-button" href={`/projects/${project.id}`}>Return to Overview</Link>
        </section>
      ) : (
        <>
          {/* Summary KPI strip matching V6 Screen 05 */}
          <section className="vr-summary-grid" aria-label="Validation summary">
            <div className="vr-kpi-card">
              <span>Passed</span>
              <b className={summary ? "is-green" : "is-muted"}>{summary ? summary.passed : "—"}</b>
            </div>
            <div className="vr-kpi-card">
              <span>Warnings</span>
              <b className={summary ? (summary.warning > 0 ? "is-warn" : "is-green") : "is-muted"}>
                {summary ? summary.warning : "—"}
              </b>
            </div>
            <div className="vr-kpi-card">
              <span>Failed</span>
              <b className={summary ? (summary.failed > 0 ? "is-error" : "is-ink") : "is-muted"}>
                {summary ? summary.failed : "—"}
              </b>
            </div>
            <div className="vr-kpi-card">
              <span>Not run</span>
              <b className="is-muted">{summary ? summary.not_run : "All"}</b>
            </div>
          </section>

          {actionBanner && (
            <aside className={`vr-banner is-${actionBanner.tone}`} role="status">
              <span className="material-symbols" aria-hidden="true">
                {actionBanner.tone === "success" ? "check_circle" : actionBanner.tone === "error" ? "error" : "warning"}
              </span>
              <span>{actionBanner.text}</span>
            </aside>
          )}

          {activeVersion.appliedFix && !actionBanner && (
            <aside className="vr-banner is-success" role="status">
              <span className="material-symbols" aria-hidden="true">check_circle</span>
              <span>
                This version includes applied fix: <strong>{activeVersion.appliedFix.title}</strong> in <code>{activeVersion.appliedFix.file}</code>. Earlier generated versions remain preserved.
              </span>
            </aside>
          )}

          {!record ? (
            <section className="vr-empty-card">
              <span className="material-symbols" aria-hidden="true">schedule</span>
              <h2>Checks have not run for Version {activeVersionNumber}</h2>
              <p>
                Run deterministic AST syntax, relative-import, dependency, README snippet, secret-exposure, environment config, provenance, and read-only policy checks. No generated Python is executed.
              </p>
              <button
                type="button"
                className="primary-button"
                disabled={running}
                onClick={handleRunChecks}
              >
                <span className="material-symbols" aria-hidden="true">play_arrow</span>
                {running ? "Running checks…" : "Run static checks"}
              </button>
            </section>
          ) : (
            <section className="vr-checks-card" aria-label="Grouped validation checks">
              {groupedChecks.map(([category, list]) => (
                <div key={category} className="vr-category-group">
                  <div className="vr-category-head">{category}</div>

                  {category === "Code Quality & Types" && resolvedFixes.length > 0 && (
                    resolvedFixes.map((fix) => (
                      <div key={`${fix.fixId}-${fix.resultVersionId}`} className="vr-resolved-row">
                        <div className="vr-issue-top">
                          <div className="vr-issue-title">
                            <span className="material-symbols is-green" aria-hidden="true">check_circle</span>
                            <b>{fix.title}</b>
                            <Link
                              className="vr-file-pill"
                              href={`/projects/${project.id}/code?version=${activeVersion.id}&file=${encodeURIComponent(fix.file)}${fix.lineStart ? `&line=${fix.lineStart}` : ""}`}
                            >
                              {fix.file}{fix.lineStart ? ` · line ${fix.lineStart}` : ""}
                            </Link>
                          </div>
                          <span className="vr-resolved-pill">Resolved</span>
                        </div>
                        <p className="vr-resolved-note">
                          Applied fix: <code>{fix.after.trim()}</code> — saved as a new version; prior version preserved.
                        </p>
                      </div>
                    ))
                  )}

                  {list.map((check) => {
                    if (!check.issues.length) {
                      return (
                        <div key={check.id} className="vr-check-row">
                          <div className="vr-check-left">
                            <span className={`material-symbols is-${check.status}`} aria-hidden="true">
                              {statusIcon(check.status)}
                            </span>
                            <div>
                              <b>{check.name}</b>
                              <small>{check.summary}</small>
                            </div>
                          </div>
                          <span className={`vr-status-label is-${check.status}`}>
                            {statusLabel(check.status)}
                          </span>
                        </div>
                      );
                    }

                    return (
                      <div key={check.id} className="vr-check-issues">
                        {check.issues.map((issue) => {
                          const fix = issue.proposed_fix;
                          const isDismissed = fix ? dismissedFixes.has(fix.id) : false;
                          const isApplying = fix ? applyingFixId === fix.id : false;
                          const tone = issue.severity === "error" ? "failed" : "warning";
                          const codeLink = issue.file
                            ? `/projects/${project.id}/code?version=${activeVersion.id}&file=${encodeURIComponent(issue.file)}${issue.line ? `&line=${issue.line}` : ""}`
                            : null;
                          return (
                            <div key={issue.id} className="vr-issue-block">
                              <div className="vr-issue-top">
                                <div className="vr-issue-title">
                                  <span className={`material-symbols is-${tone}`} aria-hidden="true">
                                    {statusIcon(tone)}
                                  </span>
                                  <b>{issue.rule}</b>
                                  {codeLink ? (
                                    <Link className="vr-file-pill" href={codeLink} title="Inspect in Code Workspace">
                                      {issue.file}{issue.line ? ` · line ${issue.line}` : ""}
                                    </Link>
                                  ) : (
                                    <span className="vr-file-pill is-static">Package</span>
                                  )}
                                </div>
                                <span className={`vr-status-label is-${tone}`}>
                                  {issue.severity === "error" ? "Failed" : "Needs attention"}
                                </span>
                              </div>

                              <div className="vr-details-grid">
                                <div>
                                  <span>What happened</span>
                                  <p>{issue.message}</p>
                                </div>
                                <div>
                                  <span>Why it matters</span>
                                  <p>{issue.why_it_matters || "Review this item before using the generated package."}</p>
                                </div>
                              </div>

                              {fix && !isDismissed && (
                                <div className="vr-diff-box">
                                  <div className="vr-diff-head">
                                    <b>Proposed code difference (Review before applying)</b>
                                    <span>Never applied silently · creates new version</span>
                                  </div>
                                  <pre className="vr-diff-pre">
                                    <code>
                                      {fix.before.split("\n").map((line, i) => (
                                        <span key={`b-${i}`} className="vr-diff-del">- {line}</span>
                                      ))}
                                      {fix.after.split("\n").map((line, i) => (
                                        <span key={`a-${i}`} className="vr-diff-add">+ {line}</span>
                                      ))}
                                    </code>
                                  </pre>
                                  <div className="vr-diff-foot">
                                    <button
                                      type="button"
                                      className="secondary-button vr-diff-btn"
                                      disabled={Boolean(applyingFixId)}
                                      onClick={() =>
                                        setDismissedFixes((prev) => new Set([...prev, fix.id]))
                                      }
                                    >
                                      Dismiss
                                    </button>
                                    <button
                                      type="button"
                                      className="primary-button vr-diff-btn"
                                      disabled={Boolean(applyingFixId)}
                                      onClick={() => handleApplyFix(issue)}
                                    >
                                      {isApplying ? "Applying & re-checking…" : "Apply fix"}
                                    </button>
                                  </div>
                                </div>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    );
                  })}
                </div>
              ))}
            </section>
          )}
          <div className="vr-meta-foot">
            {record ? (
              <span>Last checked: {new Date(record.createdAt).toLocaleString()} · Version {activeVersionNumber} of {versions.length}</span>
            ) : (
              <span>Version {activeVersionNumber} of {versions.length}</span>
            )}
            <span>Deterministic static checks only · Zero generated code executed</span>
          </div>
        </>
      )}
    </div>
  );
}
