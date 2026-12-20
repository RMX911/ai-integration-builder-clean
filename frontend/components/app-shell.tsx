"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { getProject, listProjects } from "@/lib/project-store";

type HealthState = "checking" | "online" | "offline";

const projectSections = [
  { label: "Overview", suffix: "", icon: "dashboard" },
  { label: "Code", suffix: "/code", icon: "code" },
  { label: "Configure", suffix: "/configure", icon: "tune" },
  { label: "Try It Out", suffix: "/try-it-out", icon: "science" },
];

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [health, setHealth] = useState<HealthState>("checking");
  const [helpOpen, setHelpOpen] = useState(false);
  const [projectName, setProjectName] = useState("");
  const [projectCount, setProjectCount] = useState<number | null>(null);
  const helpRef = useRef<HTMLDivElement | null>(null);

  const projectId = useMemo(() => {
    const segments = pathname.split("/").filter(Boolean);
    return segments[0] === "projects" && segments.length >= 2 && segments[1] !== "new"
      ? segments[1]
      : null;
  }, [pathname]);

  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/health", { signal: controller.signal })
      .then((response) => {
        if (!response.ok) throw new Error("API returned an error");
        return response.json();
      })
      .then(() => setHealth("online"))
      .catch(() => {
        if (!controller.signal.aborted) setHealth("offline");
      });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    let active = true;
    listProjects()
      .then((rows) => {
        if (active) setProjectCount(rows.length);
      })
      .catch(() => {
        if (active) setProjectCount(null);
      });
    if (!projectId) {
      setProjectName("");
      return () => { active = false; };
    }
    getProject(projectId)
      .then((project) => {
        if (active) setProjectName(project?.name ?? "Project");
      })
      .catch(() => {
        if (active) setProjectName("Project");
      });
    return () => { active = false; };
  }, [projectId, pathname]);

  useEffect(() => {
    if (!helpOpen) return;
    function onDocClick(event: MouseEvent) {
      if (helpRef.current && !helpRef.current.contains(event.target as Node)) {
        setHelpOpen(false);
      }
    }
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, [helpOpen]);

  const currentTitle = projectId
    ? projectName || "Project"
    : pathname.startsWith("/projects/new") ? "Create Project" : "Projects";

  return (
    <div className="app-shell">
      <aside className="app-sidebar">
        <Link className="app-brand" href="/projects" aria-label="Integration Builder projects">
          <span className="material-symbols">hub</span>
          <span>API<span className="brand-secondary"> Studio</span></span>
        </Link>

        <div className="sidebar-label">WORKSPACE</div>
        <nav className="sidebar-nav" aria-label="Workspace navigation">
          <Link
            className={`sidebar-link${pathname.startsWith("/projects") ? " active" : ""}`}
            href="/projects"
            aria-current={pathname === "/projects" ? "page" : undefined}
          >
            <span className="material-symbols">folder_code</span>
            <span>Projects</span>
            {projectCount !== null && (
              <span className="sidebar-count" aria-label={`${projectCount} projects`}>
                {projectCount}
              </span>
            )}
          </Link>
          <span className="sidebar-link disabled" aria-disabled="true" title="Analytics is not part of this MVP">
            <span className="material-symbols">bar_chart</span>Analytics
            <span className="nav-soon">LATER</span>
          </span>
          <span className="sidebar-link disabled" aria-disabled="true" title="Settings is not part of this MVP">
            <span className="material-symbols">settings</span>Settings
            <span className="nav-soon">LATER</span>
          </span>
        </nav>

        <div className="sidebar-boundary-card">
          <span className="material-symbols" aria-hidden="true">verified_user</span>
          <div>
            <b>No live credentials</b>
            <p>Code generation uses public docs only. Project data stays in this browser.</p>
          </div>
        </div>
      </aside>

      <div className="app-main">
        <header className="app-topbar">
          <div className="breadcrumbs">
            <Link href="/projects">Projects</Link>
            {(projectId || pathname.startsWith("/projects/new")) && (
              <>
                <span>/</span>
                <span>{currentTitle}</span>
              </>
            )}
          </div>
          <div className="topbar-status" ref={helpRef}>
            <span className={`connection ${health}`}>
              <span className="status-dot" />
              {health === "checking" ? "Connecting" : health === "online" ? "API connected" : "API offline"}
            </span>
            <button
              className="topbar-help-btn"
              type="button"
              aria-label="Open contextual help"
              aria-expanded={helpOpen}
              onClick={() => setHelpOpen((open) => !open)}
            >
              <span className="material-symbols" aria-hidden="true">help</span>
            </button>
            {helpOpen && (
              <div className="topbar-help-popover" role="dialog" aria-label="Workspace help">
                <div className="topbar-help-head">
                  <b>About this workspace</b>
                  <button type="button" aria-label="Close help" onClick={() => setHelpOpen(false)}>
                    <span className="material-symbols" aria-hidden="true">close</span>
                  </button>
                </div>
                <p>
                  Upload an OpenAPI or Swagger specification, select read-only GET operations, generate a deterministic Python starter package, run static checks, and optionally simulate responses with local fixtures.
                </p>
              </div>
            )}
          </div>
        </header>

        {projectId && (
          <nav className="project-nav" aria-label="Project navigation">
            <div className="project-nav-title">
              <span className="material-symbols">deployed_code</span>
              {currentTitle}
            </div>
            <div className="project-nav-links">
              {projectSections.map((section) => {
                const href = `/projects/${projectId}${section.suffix}`;
                const active = section.suffix
                  ? pathname.endsWith(section.suffix)
                  : pathname === `/projects/${projectId}`;
                return (
                  <Link
                    key={section.label}
                    href={href}
                    className={`project-nav-link${active ? " active" : ""}`}
                    aria-current={active ? "page" : undefined}
                  >
                    <span className="material-symbols">{section.icon}</span>
                    {section.label}
                  </Link>
                );
              })}
            </div>
            <div className="project-nav-actions">
              <Link
                href={`/projects/${projectId}/status`}
                className={`project-stage-pill${pathname.endsWith("/status") ? " active" : ""}`}
                title="View persisted processing status"
                aria-current={pathname.endsWith("/status") ? "page" : undefined}
              >
                <i /> PROCESSING STATUS
              </Link>
            </div>
          </nav>
        )}

        <main className="app-content">{children}</main>
      </div>
    </div>
  );
}
