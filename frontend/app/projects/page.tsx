"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { listProjects, type StoredProject } from "@/lib/project-store";
import { latestValidationForVersion } from "@/lib/validation-actions";

type StatusFilter = "All" | "Ready" | "In progress" | "Needs attention";

type RowMeta = {
  filter: Exclude<StatusFilter, "All">;
  pillLabel: string;
  pillIcon: string;
  pillTone: "ready" | "attention" | "progress" | "failed" | "pending";
  subtitle: string;
  subtitleTone: "muted" | "warn" | "error";
  actionLabel: string;
  actionHref: string;
};

function deriveRowMeta(project: StoredProject): RowMeta {
  const versions = project.generationVersions ?? [];
  const latest = versions.at(-1) ?? null;
  const versionNum = versions.length;
  const latestVal = latestValidationForVersion(project, latest?.id);
  const valSummary = latestVal?.summary ?? null;
  const fileCount = latest ? Object.keys(latest.files).length : 0;

  if (project.processingStatus === "processing") {
    return {
      filter: "In progress",
      pillLabel: "Processing",
      pillIcon: "sync",
      pillTone: "progress",
      subtitle: "Synchronous generation recorded · Inspect status",
      subtitleTone: "muted",
      actionLabel: "Inspect Status",
      actionHref: `/projects/${project.id}/status`,
    };
  }

  if (project.stage === "failed" || project.processingStatus === "failed" || project.generationError) {
    return {
      filter: "Needs attention",
      pillLabel: "Generation failed",
      pillIcon: "error",
      pillTone: "failed",
      subtitle: project.generationError || "Generation failed · retry available",
      subtitleTone: "error",
      actionLabel: "Review Error",
      actionHref: `/projects/${project.id}`,
    };
  }

  if (latest) {
    if (valSummary && (valSummary.failed > 0 || valSummary.warning > 0)) {
      const parts: string[] = [];
      if (valSummary.failed > 0) parts.push(`${valSummary.failed} failed`);
      if (valSummary.warning > 0) parts.push(`${valSummary.warning} warning${valSummary.warning === 1 ? "" : "s"}`);
      return {
        filter: "Needs attention",
        pillLabel: "Needs attention",
        pillIcon: valSummary.failed > 0 ? "error" : "warning",
        pillTone: valSummary.failed > 0 ? "failed" : "attention",
        subtitle: `${parts.join(" · ")} in Version ${versionNum} (download still available)`,
        subtitleTone: valSummary.failed > 0 ? "error" : "warn",
        actionLabel: "View Checks",
        actionHref: `/projects/${project.id}/validation?version=${latest.id}`,
      };
    }

    return {
      filter: "Ready",
      pillLabel: "Ready",
      pillIcon: "check_circle",
      pillTone: "ready",
      subtitle: `${fileCount} file${fileCount === 1 ? "" : "s"} · Version ${versionNum} starter package`,
      subtitleTone: "muted",
      actionLabel: "Review Code",
      actionHref: `/projects/${project.id}/code`,
    };
  }

  if (project.catalogue) {
    return {
      filter: "In progress",
      pillLabel: "Pending generation",
      pillIcon: "schedule",
      pillTone: "pending",
      subtitle: `${project.selectedOperationIds.length} configured · no package generated yet`,
      subtitleTone: "muted",
      actionLabel: "Open Overview",
      actionHref: `/projects/${project.id}`,
    };
  }

  return {
    filter: "In progress",
    pillLabel: "Setup needed",
    pillIcon: "schedule",
    pillTone: "pending",
    subtitle: "OpenAPI specification not uploaded yet",
    subtitleTone: "muted",
    actionLabel: "Continue Setup",
    actionHref: `/projects/${project.id}/configure`,
  };
}

export default function ProjectsPage() {
  const [projects, setProjects] = useState<StoredProject[]>([]);
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<StatusFilter>("All");
  const [openMenuId, setOpenMenuId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const tableRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    let active = true;
    listProjects()
      .then((rows) => {
        if (active) setProjects(rows);
      })
      .catch((loadError) => {
        if (active) setError(loadError instanceof Error ? loadError.message : "Could not load local projects.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!openMenuId) return;
    function onDocClick(event: MouseEvent) {
      if (tableRef.current && !tableRef.current.contains(event.target as Node)) {
        setOpenMenuId(null);
      }
    }
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, [openMenuId]);

  const rowsWithMeta = useMemo(
    () => projects.map((project) => ({ project, meta: deriveRowMeta(project) })),
    [projects],
  );

  const filtered = useMemo(() => {
    const term = search.trim().toLowerCase();
    return rowsWithMeta.filter(({ project, meta }) => {
      const apiTitle = (project.catalogue as { api?: { title?: string | null } } | null)?.api?.title ?? "";
      const matchesTerm =
        !term || `${project.name} ${project.filename ?? ""} ${apiTitle}`.toLowerCase().includes(term);
      return matchesTerm && (status === "All" || meta.filter === status);
    });
  }, [rowsWithMeta, search, status]);

  return (
    <div className="v6-pw-page">
      <header className="v6-pw-header">
        <div>
          <h1>Projects</h1>
          <p>Provide API documentation to generate reusable integration code you can inspect and download.</p>
        </div>
        <Link className="primary-button v6-pw-create" href="/projects/new">
          <span className="material-symbols" aria-hidden="true">add</span>
          <span>Create New</span>
        </Link>
      </header>

      <section className="v6-pw-toolbar" aria-label="Filter projects">
        <label className="v6-pw-search">
          <span className="material-symbols" aria-hidden="true">search</span>
          <input
            type="search"
            aria-label="Search projects"
            placeholder="Search projects or APIs..."
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </label>

        <div className="v6-pw-filters" role="group" aria-label="Filter projects by status">
          {(["All", "Ready", "In progress", "Needs attention"] as const).map((item) => (
            <button
              key={item}
              type="button"
              className={status === item ? "active" : ""}
              aria-pressed={status === item}
              onClick={() => setStatus(item)}
            >
              {item}
            </button>
          ))}
        </div>
      </section>

      {error && <div className="error-message" role="alert">{error}</div>}

      {loading ? (
        <div className="empty-panel" role="status">Loading projects saved in this browser…</div>
      ) : filtered.length === 0 ? (
        <div className="empty-panel">
          <span className="material-symbols empty-panel-icon" aria-hidden="true">folder_open</span>
          <h2>{projects.length ? "No matching projects" : "Your workspace is ready"}</h2>
          <p>
            {projects.length
              ? "Try another name or status filter."
              : "Create a project and upload an OpenAPI or Swagger file to get started."}
          </p>
          {!projects.length && (
            <Link href="/projects/new" className="primary-button">
              Create your first project
              <span className="material-symbols" aria-hidden="true">arrow_forward</span>
            </Link>
          )}
        </div>
      ) : (
        <div className="v6-pw-table-card" ref={tableRef}>
          <table className="v6-pw-table">
            <thead>
              <tr>
                <th scope="col">Project</th>
                <th scope="col">API / Provider</th>
                <th scope="col">Language</th>
                <th scope="col">Last updated</th>
                <th scope="col">Status</th>
                <th scope="col" className="is-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map(({ project, meta }) => {
                const apiInfo = (project.catalogue as { api?: { title?: string | null; version?: string | null } } | null)?.api;
                const latest = project.generationVersions.at(-1) ?? null;
                const menuOpen = openMenuId === project.id;
                return (
                  <tr key={project.id} className="v6-pw-row">
                    <td>
                      <div className="v6-pw-name-cell">
                        <Link className="v6-pw-project-link" href={`/projects/${project.id}`}>
                          {project.name}
                        </Link>
                        <small className={`v6-pw-sub is-${meta.subtitleTone}`}>
                          {meta.subtitleTone !== "muted" && (
                            <span className="material-symbols" aria-hidden="true">
                              {meta.subtitleTone === "error" ? "error" : "warning"}
                            </span>
                          )}
                          <span>{meta.subtitle}</span>
                        </small>
                      </div>
                    </td>
                    <td className="v6-pw-api-cell">
                      {apiInfo?.title
                        ? `${apiInfo.title}${apiInfo.version ? ` v${apiInfo.version}` : ""}`
                        : "Not documented yet"}
                    </td>
                    <td>
                      <span className="v6-pw-lang-chip">Python</span>
                    </td>
                    <td className="v6-pw-time-cell">{new Date(project.updatedAt).toLocaleString()}</td>
                    <td>
                      {meta.pillTone === "progress" ? (
                        <Link href={`/projects/${project.id}/status`} className={`v6-pw-pill is-${meta.pillTone}`}>
                          <span className="material-symbols" aria-hidden="true">{meta.pillIcon}</span>
                          <span>{meta.pillLabel}</span>
                        </Link>
                      ) : (
                        <span className={`v6-pw-pill is-${meta.pillTone}`} role="status">
                          <span className="material-symbols" aria-hidden="true">{meta.pillIcon}</span>
                          <span>{meta.pillLabel}</span>
                        </span>
                      )}
                    </td>
                    <td className="is-right">
                      <div className="v6-pw-actions">
                        <Link href={meta.actionHref} className="v6-pw-action-btn">
                          {meta.actionLabel}
                        </Link>
                        <div className="v6-pw-menu-wrap">
                          <button
                            type="button"
                            className="v6-pw-menu-btn"
                            aria-label={`More actions for ${project.name}`}
                            aria-expanded={menuOpen}
                            onClick={() => setOpenMenuId((cur) => (cur === project.id ? null : project.id))}
                          >
                            <span className="material-symbols" aria-hidden="true">more_vert</span>
                          </button>
                          {menuOpen && (
                            <div className="v6-pw-menu" role="menu">
                              <Link role="menuitem" href={`/projects/${project.id}`} onClick={() => setOpenMenuId(null)}>
                                Overview
                              </Link>
                              {latest && (
                                <Link role="menuitem" href={`/projects/${project.id}/code`} onClick={() => setOpenMenuId(null)}>
                                  Code Workspace
                                </Link>
                              )}
                              <Link role="menuitem" href={`/projects/${project.id}/configure`} onClick={() => setOpenMenuId(null)}>
                                Configure
                              </Link>
                              {latest && (
                                <Link
                                  role="menuitem"
                                  href={`/projects/${project.id}/validation?version=${latest.id}`}
                                  onClick={() => setOpenMenuId(null)}
                                >
                                  Validation Report
                                </Link>
                              )}
                              {latest && (
                                <Link role="menuitem" href={`/projects/${project.id}/try-it-out`} onClick={() => setOpenMenuId(null)}>
                                  Try It Out
                                </Link>
                              )}
                              <Link role="menuitem" href={`/projects/${project.id}/status`} onClick={() => setOpenMenuId(null)}>
                                Processing Status
                              </Link>
                            </div>
                          )}
                        </div>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <div className="projects-footnote">Project data is stored locally in this browser. No live credentials are collected.</div>
    </div>
  );
}
