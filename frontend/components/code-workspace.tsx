"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  getProject,
  normalizeGenerationOptions,
  type GenerationVersion,
  type StoredProject,
  type ValidationRecord,
} from "@/lib/project-store";
import { downloadGenerationZip } from "@/lib/generation-actions";
import { latestValidationForVersion, runAndStoreValidation } from "@/lib/validation-actions";

type CatalogueOperation = {
  id: string;
  method: string;
  path: string;
  operation_id?: string | null;
  summary?: string | null;
  source_reference?: string;
};
type Catalogue = {
  api?: { title?: string | null; version?: string | null };
  operations?: CatalogueOperation[];
};

type BottomTab = "problems" | "output" | "terminal" | "operations";

type TreeFolder = {
  kind: "folder";
  name: string;
  path: string;
  children: TreeNode[];
};
type TreeFile = {
  kind: "file";
  name: string;
  path: string;
};
type TreeNode = TreeFolder | TreeFile;

type TerminalEntry = {
  id: string;
  command: string;
  lines: string[];
  tone?: "default" | "success" | "warn";
};

function highlightedLine(line: string) {
  const tokens =
    /(#.*$|""".*?"""|'''[^']*'''|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b(?:async|await|class|def|from|import|return|with|as|if|else|elif|try|except|raise|for|in|while|None|True|False|and|or|not|pass|yield)\b|\b\d+\b)/g;
  const parts: ReactNode[] = [];
  let cursor = 0;
  for (const match of line.matchAll(tokens)) {
    const index = match.index ?? 0;
    if (index > cursor) parts.push(line.slice(cursor, index));
    const value = match[0];
    const kind = value.startsWith("#")
      ? "comment"
      : /^['"]/.test(value)
        ? "string"
        : /^\d/.test(value)
          ? "number"
          : "keyword";
    parts.push(
      <span className={`syntax-${kind}`} key={`${index}-${kind}`}>
        {value}
      </span>,
    );
    cursor = index + value.length;
  }
  if (cursor < line.length) parts.push(line.slice(cursor));
  return parts.length ? parts : " ";
}

function buildFileTree(filePaths: string[]): TreeNode[] {
  const root: TreeFolder = { kind: "folder", name: "", path: "", children: [] };
  const folderMap = new Map<string, TreeFolder>([["", root]]);

  for (const fullPath of [...filePaths].sort((a, b) => a.localeCompare(b))) {
    const parts = fullPath.split("/");
    let currentPath = "";
    let parent = root;
    for (let i = 0; i < parts.length - 1; i++) {
      const part = parts[i];
      currentPath = currentPath ? `${currentPath}/${part}` : part;
      let folder = folderMap.get(currentPath);
      if (!folder) {
        folder = { kind: "folder", name: part, path: currentPath, children: [] };
        folderMap.set(currentPath, folder);
        parent.children.push(folder);
      }
      parent = folder;
    }
    parent.children.push({
      kind: "file",
      name: parts[parts.length - 1],
      path: fullPath,
    });
  }

  function sortNodes(nodes: TreeNode[]): TreeNode[] {
    nodes.sort((a, b) => {
      if (a.kind !== b.kind) return a.kind === "folder" ? -1 : 1;
      return a.name.localeCompare(b.name);
    });
    for (const node of nodes) {
      if (node.kind === "folder") sortNodes(node.children);
    }
    return nodes;
  }

  return sortNodes(root.children);
}

function fileIcon(filePath: string): string {
  const lower = filePath.toLowerCase();
  if (lower.endsWith("/auth.py") || lower === "auth.py") return "key";
  if (lower.endsWith(".py")) return "code";
  if (lower.endsWith(".md")) return "description";
  if (lower.includes(".env")) return "tune";
  return "settings";
}

function fileLanguageLabel(filePath: string): string {
  if (filePath.endsWith(".py")) return "Python · UTF-8";
  if (filePath.endsWith(".md")) return "Markdown · UTF-8";
  if (filePath.includes(".env")) return "Environment template · UTF-8";
  if (filePath.endsWith(".txt")) return "Plain text · UTF-8";
  return "UTF-8";
}

function explainFile(filePath: string, sourceContent: string): string {
  const base = filePath.split("/").pop() ?? filePath;
  if (filePath.includes("/operations/") && base === "__init__.py") {
    return "Re-exports the selected read-only GET operation wrappers included in this generated version.";
  }
  if (filePath.includes("/operations/")) {
    return "Generated synchronous wrapper for one documented GET operation, retaining its OpenAPI source pointer.";
  }
  if (base === "client.py") {
    return "Reusable synchronous httpx.Client wrapper handling base URL, timeout, environment-based auth, and basic error handling.";
  }
  if (base === "auth.py") {
    return "Authentication scaffolding helper reading documented credential values from environment variables; no OAuth exchange.";
  }
  if (base === "config.py") {
    return "Environment-driven base URL, default request timeout, and documented auth configuration placeholders.";
  }
  if (base === "exceptions.py") {
    return "Base exception classes (IntegrationAPIError and MissingCredentialsError) raised by the generated client.";
  }
  if (base === "pagination.py") {
    return "Generic cursor-pagination helper emitted because the specification documented an explicit x-pagination mapping.";
  }
  if (base === "__init__.py") {
    return "Package entry point exporting APIClient for local integration imports.";
  }
  if (base === "README.md") {
    return "Generated setup guide, environment variable instructions, usage snippet, included operations, and warnings.";
  }
  if (base === ".env.example") {
    return "Placeholder environment configuration template with no real credentials or hardcoded secrets.";
  }
  if (base === "requirements.txt") {
    return "Declared runtime Python dependency list for the generated package.";
  }
  return `Generated file containing ${sourceContent.split("\n").length} lines.`;
}

function extractOperationSourceRef(source: string): string | null {
  const match = source.match(/^OPERATION_SOURCE\s*=\s*['"]([^'"]+)['"]/m);
  return match ? match[1] : null;
}

function pickInitialTabs(fileNames: string[]): string[] {
  if (!fileNames.length) return [];
  const preferred = [
    fileNames.find((name) => name.endsWith("/client.py")),
    fileNames.find((name) => name.includes("/operations/") && !name.endsWith("__init__.py")),
    fileNames.find((name) => name === "README.md"),
  ].filter((item): item is string => Boolean(item));
  const unique = [...new Set(preferred)];
  if (!unique.length) return [fileNames[0]];
  return unique.slice(0, 3);
}

function slugLabel(name: string): string {
  return name.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "") || "package";
}

function parseValidationIssues(record: ValidationRecord | null) {
  if (!record) return [];
  return record.issues.map((issue, index) => {
    const file = typeof issue.file === "string" ? issue.file : null;
    const line = typeof issue.line === "number" ? issue.line : null;
    const severity = typeof issue.severity === "string" ? issue.severity.toLowerCase() : "warning";
    const title = typeof issue.rule === "string" ? issue.rule : "Validation check";
    const message = typeof issue.message === "string" ? issue.message : JSON.stringify(issue);
    return { id: `issue-${index}`, file, line, severity, title, message };
  });
}

function defaultFolders(tree: TreeNode[]): Set<string> {
  const set = new Set<string>();
  function walk(nodes: TreeNode[]) {
    for (const node of nodes) {
      if (node.kind === "folder") {
        set.add(node.path);
        walk(node.children);
      }
    }
  }
  walk(tree);
  return set;
}

function formatBytes(text: string): string {
  const bytes = new TextEncoder().encode(text).length;
  return bytes < 1024 ? `${bytes} B` : `${(bytes / 1024).toFixed(1)} KB`;
}

function downloadSingleFile(filePath: string, content: string) {
  const name = filePath.split("/").pop() || "file.txt";
  const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function CodeWorkspace({
  projectId,
  initialVersionId = null,
  initialFile = null,
  initialLine = null,
}: {
  projectId: string;
  initialVersionId?: string | null;
  initialFile?: string | null;
  initialLine?: number | null;
}) {
  const [project, setProject] = useState<StoredProject | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [activeVersionId, setActiveVersionId] = useState("");
  const [activeFile, setActiveFile] = useState("");
  const [openTabs, setOpenTabs] = useState<string[]>([]);
  const [explorerOpen, setExplorerOpen] = useState(true);
  const [expandedFolders, setExpandedFolders] = useState<Set<string>>(new Set());
  const [healthOpen, setHealthOpen] = useState(false);
  const [noticeDismissed, setNoticeDismissed] = useState(false);
  const [bottomExpanded, setBottomExpanded] = useState(false);
  const [bottomTab, setBottomTab] = useState<BottomTab>("problems");
  const [selectedProblemId, setSelectedProblemId] = useState<string | null>(null);
  const [highlightedLineNum, setHighlightedLineNum] = useState<number | null>(null);
  const [copyFeedback, setCopyFeedback] = useState(false);
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [validating, setValidating] = useState(false);
  const [terminalLog, setTerminalLog] = useState<TerminalEntry[]>([]);
  const healthContainerRef = useRef<HTMLDivElement | null>(null);
  const lineRefs = useRef<Record<number, HTMLDivElement | null>>({});

  useEffect(() => {
    let active = true;
    getProject(projectId)
      .then((value) => {
        if (!active) return;
        setProject(value);
        const versions = value?.generationVersions ?? [];
        const matched = initialVersionId ? versions.find((v) => v.id === initialVersionId) : null;
        const chosen = matched ?? versions.at(-1);
        if (chosen) {
          const names = Object.keys(chosen.files).sort((a, b) => a.localeCompare(b));
          const tabs = pickInitialTabs(names);
          const targetFile = initialFile && names.includes(initialFile) ? initialFile : tabs[0] ?? names[0] ?? "";
          const nextTabs = targetFile && !tabs.includes(targetFile) ? [...tabs, targetFile].slice(-5) : tabs;
          setActiveVersionId(chosen.id);
          setOpenTabs(nextTabs);
          setActiveFile(targetFile);
          if (initialFile && initialLine && Number.isFinite(initialLine)) {
            setHighlightedLineNum(initialLine);
          }
          setExpandedFolders(defaultFolders(buildFileTree(names)));
        }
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
  }, [projectId, initialVersionId, initialFile, initialLine]);

  useEffect(() => {
    if (!healthOpen) return;
    function handleOutside(event: MouseEvent) {
      if (healthContainerRef.current && !healthContainerRef.current.contains(event.target as Node)) {
        setHealthOpen(false);
      }
    }
    function handleEscape(event: KeyboardEvent) {
      if (event.key === "Escape") setHealthOpen(false);
    }
    document.addEventListener("mousedown", handleOutside);
    document.addEventListener("keydown", handleEscape);
    return () => {
      document.removeEventListener("mousedown", handleOutside);
      document.removeEventListener("keydown", handleEscape);
    };
  }, [healthOpen]);

  useEffect(() => {
    if (highlightedLineNum && lineRefs.current[highlightedLineNum]) {
      lineRefs.current[highlightedLineNum]?.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }, [highlightedLineNum, activeFile]);

  const versions = project?.generationVersions ?? [];
  const activeVersionIndex = versions.findIndex((version) => version.id === activeVersionId);
  const activeVersionNumber = activeVersionIndex >= 0 ? activeVersionIndex + 1 : versions.length;
  const activeVersion = (activeVersionIndex >= 0 ? versions[activeVersionIndex] : versions.at(-1)) ?? null;
  const files = activeVersion?.files ?? {};
  const fileNames = useMemo(() => Object.keys(files).sort((a, b) => a.localeCompare(b)), [files]);
  const fileTree = useMemo(() => buildFileTree(fileNames), [fileNames]);
  const safeActiveFile = fileNames.includes(activeFile) ? activeFile : fileNames[0] ?? "";
  const currentSource = safeActiveFile ? files[safeActiveFile] ?? "" : "";
  const sourceLines = useMemo(() => currentSource.split("\n"), [currentSource]);
  const operationSourceRef = useMemo(() => extractOperationSourceRef(currentSource), [currentSource]);

  const catalogue = (project?.catalogue ?? null) as Catalogue | null;
  const operations = catalogue?.operations ?? [];
  const included = useMemo(
    () => operations.filter((operation) => activeVersion?.operationIds?.includes(operation.id)),
    [operations, activeVersion],
  );
  const warnings = activeVersion?.warnings ?? [];
  const versionOptions = normalizeGenerationOptions(activeVersion?.options);
  const latestValidation = latestValidationForVersion(project, activeVersion?.id);
  const validationIssues = useMemo(() => parseValidationIssues(latestValidation), [latestValidation]);
  const validationSummary = latestValidation?.summary ?? null;
  const validationPassedCount = validationSummary?.passed ?? 0;
  const validationErrorCount = validationSummary?.failed ?? validationIssues.filter((issue) => issue.severity === "error" || issue.severity === "failed").length;
  const validationWarnCount = validationSummary?.warning ?? validationIssues.filter((issue) => issue.severity === "warning" || issue.severity === "warn").length;
  const validationNotRunCount = validationSummary?.not_run ?? 0;

  async function handleRunChecks() {
    if (!activeVersion) return;
    setValidating(true);
    setError("");
    try {
      const result = await runAndStoreValidation(projectId, activeVersion.id);
      setProject(result.project);
      setNoticeDismissed(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Static validation failed.");
    } finally {
      setValidating(false);
    }
  }

  function chooseVersion(version: GenerationVersion) {
    const names = Object.keys(version.files).sort((a, b) => a.localeCompare(b));
    const tabs = pickInitialTabs(names);
    setActiveVersionId(version.id);
    setOpenTabs(tabs);
    setActiveFile(tabs[0] ?? names[0] ?? "");
    setExpandedFolders(defaultFolders(buildFileTree(names)));
    setHighlightedLineNum(null);
    setSelectedProblemId(null);
    setNoticeDismissed(false);
    setTerminalLog([]);
  }

  function openFile(filePath: string, lineNumber: number | null = null) {
    if (!fileNames.includes(filePath)) return;
    setActiveFile(filePath);
    setHighlightedLineNum(lineNumber);
    setOpenTabs((prev) => {
      if (prev.includes(filePath)) return prev;
      return [...prev, filePath].slice(-5);
    });
  }

  function closeTab(filePath: string) {
    setOpenTabs((prev) => {
      if (prev.length <= 1) return prev;
      const next = prev.filter((item) => item !== filePath);
      if (filePath === safeActiveFile) {
        setActiveFile(next[next.length - 1] ?? fileNames[0] ?? "");
        setHighlightedLineNum(null);
      }
      return next;
    });
  }

  function toggleFolder(folderPath: string) {
    setExpandedFolders((prev) => {
      const next = new Set(prev);
      if (next.has(folderPath)) next.delete(folderPath);
      else next.add(folderPath);
      return next;
    });
  }

  async function copyActiveCode() {
    if (!currentSource) return;
    try {
      await navigator.clipboard.writeText(currentSource);
      setCopyFeedback(true);
      window.setTimeout(() => setCopyFeedback(false), 1500);
    } catch {
      setError("Could not copy code to the clipboard in this browser.");
    }
  }

  async function downloadZip() {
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

  function openBottomPanel(tab: BottomTab) {
    setBottomTab(tab);
    setBottomExpanded(true);
    setHealthOpen(false);
  }

  function runPredefinedAction(action: "manifest" | "operations" | "metadata" | "notes") {
    if (!activeVersion) return;
    const id = `${action}-${Date.now()}`;
    if (action === "manifest") {
      setTerminalLog((prev) => [
        ...prev,
        {
          id,
          command: "inspect manifest",
          tone: "default",
          lines: [
            `Version ${activeVersionNumber} · ${fileNames.length} generated files:`,
            ...fileNames.map((name) => `  ${name} (${formatBytes(files[name] ?? "")})`),
          ],
        },
      ]);
      return;
    }
    if (action === "operations") {
      setTerminalLog((prev) => [
        ...prev,
        {
          id,
          command: "list included-operations",
          tone: "default",
          lines: included.length
            ? included.map((op) => `  ${op.method} ${op.path} (${op.source_reference ?? op.id})`)
            : ["  No operation metadata available for this version."],
        },
      ]);
      return;
    }
    if (action === "metadata") {
      setTerminalLog((prev) => [
        ...prev,
        {
          id,
          command: "inspect generation-metadata",
          tone: "default",
          lines: [
            `  Source file: ${activeVersion.sourceFilename ?? project?.filename ?? "OpenAPI file"}`,
            `  Source SHA-256: ${activeVersion.sourceDigest ?? "not recorded"}`,
            `  Package name: ${versionOptions.packageName}`,
            `  Default timeout: ${versionOptions.timeoutSeconds}s`,
            `  Include README.md: ${versionOptions.includeReadme ? "yes" : "no"}`,
            `  Include .env.example: ${versionOptions.includeEnvExample ? "yes" : "no"}`,
            "  Validation checks: Not run (Stage 6)",
          ],
        },
      ]);
      return;
    }
    setTerminalLog((prev) => [
      ...prev,
      {
        id,
        command: "show generation-notes",
        tone: warnings.length ? "warn" : "success",
        lines: warnings.length
          ? warnings.map((note, idx) => `  [${idx + 1}] ${note}`)
          : ["  No generation warnings or notes recorded for this version."],
      },
    ]);
  }

  function renderTree(nodes: TreeNode[], depth = 0): ReactNode {
    return nodes.map((node) => {
      if (node.kind === "folder") {
        const expanded = expandedFolders.has(node.path);
        return (
          <div key={node.path} className="cw-tree-group">
            <button
              type="button"
              className="cw-tree-folder"
              style={{ paddingLeft: `${8 + depth * 12}px` }}
              aria-expanded={expanded}
              onClick={() => toggleFolder(node.path)}
            >
              <span className="material-symbols cw-tree-chevron" aria-hidden="true">
                {expanded ? "expand_more" : "chevron_right"}
              </span>
              <span className="material-symbols cw-tree-folder-icon" aria-hidden="true">
                {expanded ? "folder_open" : "folder"}
              </span>
              <span>{node.name}</span>
            </button>
            {expanded && <div className="cw-tree-children">{renderTree(node.children, depth + 1)}</div>}
          </div>
        );
      }

      const active = node.path === safeActiveFile;
      const isAuth = node.name === "auth.py";
      const fileIssueCount = validationIssues.filter((issue) => issue.file === node.path).length;
      return (
        <button
          key={node.path}
          type="button"
          className={`cw-tree-file${active ? " active" : ""}`}
          style={{ paddingLeft: `${26 + depth * 12}px` }}
          aria-current={active ? "true" : undefined}
          onClick={() => openFile(node.path)}
          title={node.path}
        >
          <span className="cw-tree-file-left">
            <span className={`material-symbols cw-tree-file-icon${isAuth ? " is-auth" : ""}`} aria-hidden="true">
              {fileIcon(node.path)}
            </span>
            <span className="cw-tree-file-name">{node.name}</span>
          </span>
          {fileIssueCount > 0 ? (
            <span className="cw-file-warn-badge" title={`${fileIssueCount} issue${fileIssueCount === 1 ? "" : "s"}`}>
              {fileIssueCount}
            </span>
          ) : isAuth ? (
            <span className="cw-file-tag">Scaffold</span>
          ) : null}
        </button>
      );
    });
  }

  if (loading) return <div className="loading-card" role="status">Loading generated package…</div>;
  if (!project) {
    return (
      <section className="overview-error">
        <h1>Project unavailable</h1>
        <p>{error || "This project is not stored in this browser."}</p>
        <Link href="/projects" className="secondary-button">Back to Projects</Link>
      </section>
    );
  }

  const problemBadgeText = latestValidation
    ? `${validationErrorCount} err · ${validationWarnCount} warn`
    : warnings.length
      ? `${warnings.length} note${warnings.length === 1 ? "" : "s"}`
      : "Not run";

  return (
    <section className="cw-page" aria-label="Generated code workspace">
      {/* Project Header matching V6 Screen 04 */}
      <header className="cw-header">
        <div className="cw-header-copy">
          <div className="cw-title-row">
            <h1>{project.name}</h1>
            {activeVersion && (
              <span className="cfg-generated-pill" role="status">
                <span className="material-symbols" aria-hidden="true">check_circle</span>
                Generated
              </span>
            )}
          </div>
          <p className="cw-subtitle">
            {catalogue?.api?.title ?? project.filename ?? "API documentation"}
            {catalogue?.api?.version ? ` · v${catalogue.api.version}` : ""}
            {activeVersion
              ? ` · Python · ${fileNames.length} files · Version ${activeVersionNumber} of ${versions.length}`
              : " · Python · No package generated yet"}
          </p>
        </div>

        <div className="cw-header-actions">
          {versions.length > 0 && (
            <label className="cw-version-label">
              <span>Version</span>
              <select
                aria-label="Generation version"
                value={activeVersion?.id ?? ""}
                onChange={(event) => {
                  const chosen = versions.find((item) => item.id === event.target.value);
                  if (chosen) chooseVersion(chosen);
                }}
              >
                {versions.map((version, index) => (
                  <option key={version.id} value={version.id}>
                    Version {index + 1} · {new Date(version.createdAt).toLocaleString()}
                  </option>
                ))}
              </select>
            </label>
          )}
          {activeVersion && (
            <button type="button" className="primary-button cw-download-btn" onClick={downloadZip} disabled={downloadBusy}>
              <span className="material-symbols" aria-hidden="true">download</span>
              {downloadBusy ? "Preparing ZIP…" : "Download Code (ZIP)"}
            </button>
          )}
        </div>
      </header>

      {error && <div className="error-message cw-error" role="alert">{error}</div>}

      {!activeVersion ? (
        <div className="code-empty project-card">
          <span className="material-symbols" aria-hidden="true">terminal</span>
          <h2>{project.selectedOperationIds.length ? "Ready to generate" : "Select operations first"}</h2>
          <p>
            {project.sourceSpecification
              ? "Generate a modular Python package from the stored OpenAPI source and current operation selection."
              : "Re-upload this project's original OpenAPI file in Configure so generation can use its full security and operation details."}
          </p>
          {!project.sourceSpecification && (
            <Link className="secondary-button" href={`/projects/${project.id}/configure`}>
              Replace OpenAPI specification
            </Link>
          )}
          <Link className="primary-button" href={`/projects/${project.id}`}>
            Return to Overview
            <span className="material-symbols" aria-hidden="true">arrow_forward</span>
          </Link>
        </div>
      ) : (
        <>
          {/* Unobtrusive notice banner (real validation results or generation notes) */}
          {!noticeDismissed && latestValidation && (validationErrorCount > 0 || validationWarnCount > 0) ? (
            <aside className={`cw-notice-banner${validationErrorCount > 0 ? " is-error" : ""}`} role="status">
              <div className="cw-notice-main">
                <span className="material-symbols" aria-hidden="true">{validationErrorCount > 0 ? "error" : "warning"}</span>
                <span>
                  Validation for <strong>Version {activeVersionNumber}</strong> found{" "}
                  <strong>
                    {validationErrorCount > 0 ? `${validationErrorCount} failed` : ""}
                    {validationErrorCount > 0 && validationWarnCount > 0 ? " and " : ""}
                    {validationWarnCount > 0 ? `${validationWarnCount} warning${validationWarnCount === 1 ? "" : "s"}` : ""}
                  </strong>.
                </span>
              </div>
              <div className="cw-notice-actions">
                <Link className="cw-notice-btn" href={`/projects/${project.id}/validation?version=${activeVersion.id}`}>
                  Review Report
                </Link>
                <button
                  type="button"
                  className="cw-notice-close"
                  aria-label="Dismiss notification"
                  onClick={() => setNoticeDismissed(true)}
                >
                  <span className="material-symbols" aria-hidden="true">close</span>
                </button>
              </div>
            </aside>
          ) : !noticeDismissed && warnings.length > 0 ? (
            <aside className="cw-notice-banner" role="status">
              <div className="cw-notice-main">
                <span className="material-symbols" aria-hidden="true">warning</span>
                <span>
                  Generation for <strong>Version {activeVersionNumber}</strong> recorded{" "}
                  <strong>{warnings.length} note{warnings.length === 1 ? "" : "s"}</strong>.
                  {latestValidation ? " Static checks have passed on remaining items." : " Static validation checks have not run yet."}
                </span>
              </div>
              <div className="cw-notice-actions">
                <button type="button" className="cw-notice-btn" onClick={() => openBottomPanel("output")}>
                  Review Output
                </button>
                <Link className="cw-notice-btn" href={`/projects/${project.id}/validation?version=${activeVersion.id}`}>
                  {latestValidation ? "View Report" : "Run Checks"}
                </Link>
                <button
                  type="button"
                  className="cw-notice-close"
                  aria-label="Dismiss notification"
                  onClick={() => setNoticeDismissed(true)}
                >
                  <span className="material-symbols" aria-hidden="true">close</span>
                </button>
              </div>
            </aside>
          ) : null}

          {/* IDE Development Workspace Card */}
          <section className="cw-ide" aria-label="Code development workspace">
            {/* Top IDE Toolbar */}
            <div className="cw-toolbar">
              <div className="cw-toolbar-left">
                <button
                  type="button"
                  className={`cw-tool-btn${explorerOpen ? " is-active" : ""}`}
                  aria-expanded={explorerOpen}
                  aria-controls="file-explorer-aside"
                  onClick={() => setExplorerOpen((open) => !open)}
                >
                  <span className="material-symbols" aria-hidden="true">dock_to_right</span>
                  <span>Explorer</span>
                </button>

                <div role="tablist" aria-label="Open files" className="cw-editor-tabs">
                  {openTabs.filter((tab) => fileNames.includes(tab)).map((tabPath) => {
                    const isSelected = tabPath === safeActiveFile;
                    const tabHasIssues = validationIssues.some((issue) => issue.file === tabPath);
                    return (
                      <div key={tabPath} className={`cw-editor-tab${isSelected ? " active" : ""}`}>
                        <button
                          type="button"
                          role="tab"
                          aria-selected={isSelected}
                          className="cw-editor-tab-btn"
                          onClick={() => openFile(tabPath)}
                          title={tabPath}
                        >
                          <span className="material-symbols" aria-hidden="true">{fileIcon(tabPath)}</span>
                          <span>{tabPath.split("/").pop() ?? tabPath}</span>
                          {tabHasIssues && <span className="cw-tab-dot" aria-label="Has validation issues" />}
                        </button>
                        {openTabs.length > 1 && (
                          <button
                            type="button"
                            className="cw-tab-close"
                            aria-label={`Close ${tabPath}`}
                            onClick={() => closeTab(tabPath)}
                          >
                            ×
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>

              <div className="cw-toolbar-right" ref={healthContainerRef}>
                {/* Compact Code Health Summary */}
                <button
                  type="button"
                  id="code-health-btn"
                  className="cw-health-btn"
                  aria-expanded={healthOpen}
                  aria-controls="code-health-popover"
                  onClick={() => setHealthOpen((open) => !open)}
                >
                  <span
                    className={`material-symbols${
                      latestValidation
                        ? validationErrorCount > 0
                          ? " is-error"
                          : validationWarnCount > 0
                            ? " is-warn"
                            : " is-checked"
                        : " is-not-run"
                    }`}
                    aria-hidden="true"
                  >
                    {latestValidation ? (validationErrorCount ? "error" : validationWarnCount ? "warning" : "check_circle") : "schedule"}
                  </span>
                  {latestValidation ? (
                    <>
                      <span>{validationPassedCount} passed</span>
                      <span className="cw-sep" aria-hidden="true">·</span>
                      <span>{validationWarnCount} warning{validationWarnCount === 1 ? "" : "s"}</span>
                      <span className="cw-sep" aria-hidden="true">·</span>
                      <span>{validationErrorCount} failed</span>
                    </>
                  ) : (
                    <>
                      <span>Checks: Not run</span>
                    </>
                  )}
                </button>

                {healthOpen && (
                  <div
                    id="code-health-popover"
                    role="dialog"
                    aria-label="Code Health summary"
                    className="cw-health-popover"
                  >
                    <div className="cw-health-pop-head">
                      <b>Code Health Summary</b>
                      <span className={`cw-health-badge${latestValidation ? (validationErrorCount ? " is-error" : validationWarnCount ? " is-warn" : " is-pass") : ""}`}>
                        {latestValidation ? latestValidation.status : "Not run"}
                      </span>
                    </div>
                    <div className="cw-health-grid">
                      <div>
                        <b>{latestValidation ? validationPassedCount : "—"}</b>
                        <span>Passed</span>
                      </div>
                      <div>
                        <b>{latestValidation ? validationWarnCount : "—"}</b>
                        <span>Warn</span>
                      </div>
                      <div>
                        <b>{latestValidation ? validationErrorCount : "—"}</b>
                        <span>Failed</span>
                      </div>
                      <div>
                        <b>{latestValidation ? validationNotRunCount : "All"}</b>
                        <span>Not run</span>
                      </div>
                    </div>
                    <p>
                      {latestValidation
                        ? `Last checked at ${new Date(latestValidation.createdAt).toLocaleString()} for Version ${activeVersionNumber}.`
                        : `Static validation checks have not run yet for Version ${activeVersionNumber}. Generation created ${fileNames.length} files with ${warnings.length} note${warnings.length === 1 ? "" : "s"}.`}
                    </p>
                    <div className="cw-health-pop-foot">
                      <button type="button" className="cw-link-btn" onClick={() => openBottomPanel("problems")}>
                        Open Problems
                      </button>
                      <Link
                        className="cw-pop-action"
                        href={`/projects/${project.id}/validation?version=${activeVersion.id}`}
                        onClick={() => setHealthOpen(false)}
                      >
                        {latestValidation ? "Review All Checks" : "Run & Review Checks"}
                      </Link>
                    </div>
                  </div>
                )}

                <button type="button" className="cw-tool-btn" onClick={copyActiveCode} disabled={!currentSource}>
                  <span className="material-symbols" aria-hidden="true">{copyFeedback ? "check" : "content_copy"}</span>
                  <span>{copyFeedback ? "Copied" : "Copy"}</span>
                </button>
                <button
                  type="button"
                  className="cw-tool-btn"
                  onClick={() => safeActiveFile && downloadSingleFile(safeActiveFile, currentSource)}
                  disabled={!safeActiveFile}
                >
                  <span className="material-symbols" aria-hidden="true">download</span>
                  <span>File</span>
                </button>
              </div>
            </div>

            {/* Middle Row: Collapsible Folder Tree Explorer + Dominant Editor */}
            <div className="cw-body">
              {explorerOpen && (
                <aside id="file-explorer-aside" className="cw-explorer" aria-label="Project file explorer">
                  <div className="cw-explorer-head">
                    <span>EXPLORER</span>
                    <span>{fileNames.length} files</span>
                  </div>
                  <nav className="cw-explorer-tree" aria-label="File hierarchy">
                    {renderTree(fileTree)}
                  </nav>
                </aside>
              )}

              <div className="cw-editor-col">
                <div className="cw-breadcrumb">
                  <div className="cw-breadcrumb-path">
                    <span>{slugLabel(project.name)}</span>
                    <span aria-hidden="true">/</span>
                    <code>{safeActiveFile || "No file selected"}</code>
                  </div>
                  <span className="cw-editor-meta">
                    {fileLanguageLabel(safeActiveFile)} · {sourceLines.length} lines
                  </span>
                </div>

                <div className="cw-editor-content" aria-label={`Contents of ${safeActiveFile}`}>
                  {sourceLines.map((line, index) => {
                    const lineNumber = index + 1;
                    const isHighlighted = highlightedLineNum === lineNumber;
                    return (
                      <div
                        key={`${safeActiveFile}-${lineNumber}`}
                        ref={(el) => {
                          lineRefs.current[lineNumber] = el;
                        }}
                        className={`cw-code-line${isHighlighted ? " is-highlighted" : ""}`}
                      >
                        <span className="cw-line-num">{lineNumber}</span>
                        <code>{safeActiveFile.endsWith(".py") ? highlightedLine(line) : line || " "}</code>
                      </div>
                    );
                  })}
                </div>

                <div className="cw-file-footer">
                  <p>{explainFile(safeActiveFile, currentSource)}</p>
                  <span className="cw-file-source">
                    {operationSourceRef ? (
                      <>OpenAPI: <code>{operationSourceRef}</code></>
                    ) : (
                      <>Version {activeVersionNumber} · {activeVersion.sourceDigest ? `SHA-256 ${activeVersion.sourceDigest.slice(0, 12)}` : "Deterministic output"}</>
                    )}
                  </span>
                </div>
              </div>
            </div>

            {/* Integrated Bottom Panel (Collapsed by default in V6 - 04) */}
            <div className="cw-bottom-panel">
              <div className="cw-bp-bar">
                <div role="tablist" aria-label="Integrated workspace panels" className="cw-bp-tabs">
                  <button
                    type="button"
                    role="tab"
                    id="bp-tab-problems"
                    aria-selected={bottomExpanded && bottomTab === "problems"}
                    className={`cw-bp-tab${bottomExpanded && bottomTab === "problems" ? " active" : ""}`}
                    onClick={() => openBottomPanel("problems")}
                  >
                    <span>Problems</span>
                    <span
                      className={`cw-bp-badge${
                        latestValidation
                          ? validationErrorCount > 0
                            ? " is-error"
                            : validationWarnCount > 0
                              ? " is-warn"
                              : " is-pass"
                          : warnings.length
                            ? " is-warn"
                            : ""
                      }`}
                    >
                      {problemBadgeText}
                    </span>
                  </button>
                  <button
                    type="button"
                    role="tab"
                    id="bp-tab-output"
                    aria-selected={bottomExpanded && bottomTab === "output"}
                    className={`cw-bp-tab${bottomExpanded && bottomTab === "output" ? " active" : ""}`}
                    onClick={() => openBottomPanel("output")}
                  >
                    <span>Output</span>
                    <span className="cw-bp-badge">{warnings.length + 3}</span>
                  </button>
                  <button
                    type="button"
                    role="tab"
                    id="bp-tab-terminal"
                    aria-selected={bottomExpanded && bottomTab === "terminal"}
                    className={`cw-bp-tab${bottomExpanded && bottomTab === "terminal" ? " active" : ""}`}
                    onClick={() => openBottomPanel("terminal")}
                  >
                    <span>Terminal</span>
                    <span className="cw-bp-hint">(Restricted)</span>
                  </button>
                  <button
                    type="button"
                    role="tab"
                    id="bp-tab-operations"
                    aria-selected={bottomExpanded && bottomTab === "operations"}
                    className={`cw-bp-tab${bottomExpanded && bottomTab === "operations" ? " active" : ""}`}
                    onClick={() => openBottomPanel("operations")}
                  >
                    <span>Included ops</span>
                    <span className="cw-bp-badge">{included.length}</span>
                  </button>
                </div>

                  <div className="cw-bp-right">
                    <Link
                      className="cw-bp-report-link"
                      href={`/projects/${project.id}/validation?version=${activeVersion.id}`}
                    >
                      {latestValidation ? "View Full Report" : "Run Checks"}
                    </Link>
                    <button
                      type="button"
                      id="toggle-bottom-panel-btn"
                      className="cw-bp-toggle"
                      aria-expanded={bottomExpanded}
                      aria-controls="bottom-panel-body"
                      onClick={() => setBottomExpanded((open) => !open)}
                    >
                      <span className="material-symbols" aria-hidden="true">
                        {bottomExpanded ? "keyboard_arrow_down" : "keyboard_arrow_up"}
                      </span>
                      <span>{bottomExpanded ? "Collapse" : "Expand"}</span>
                    </button>
                  </div>
              </div>

              {bottomExpanded && (
                <div id="bottom-panel-body" className="cw-bp-body">
                  {/* PROBLEMS PANEL (V6 - 04a) */}
                  {bottomTab === "problems" && (
                    <div role="tabpanel" aria-labelledby="bp-tab-problems" className="cw-problems">
                      <div className="cw-problems-head">
                        <span>
                          {latestValidation
                            ? `Errors (${validationErrorCount}) · Warnings (${validationWarnCount}) · Passed (${validationPassedCount}) · Not run (${validationNotRunCount})`
                            : `Static checks: Not run · Generation notes (${warnings.length})`}
                        </span>
                        <span className="cw-problems-head-actions">
                          {!latestValidation && (
                            <button
                              type="button"
                              className="cw-link-btn"
                              disabled={validating}
                              onClick={handleRunChecks}
                            >
                              {validating ? "Running…" : "Run checks now"}
                            </button>
                          )}
                          <Link
                            className="cw-link-btn"
                            href={`/projects/${project.id}/validation?version=${activeVersion.id}`}
                          >
                            {latestValidation ? "Open Validation Report" : "Review checks"}
                          </Link>
                        </span>
                      </div>

                      {latestValidation && validationIssues.length === 0 ? (
                        <div className="cw-bp-empty">
                          All automated static checks passed for Version {activeVersionNumber} ({validationNotRunCount} check{validationNotRunCount === 1 ? "" : "s"} remain Not run).
                        </div>
                      ) : validationIssues.length > 0 ? (
                        validationIssues.map((issue) => (
                          <button
                            key={issue.id}
                            type="button"
                            className={`cw-problem-row${selectedProblemId === issue.id ? " is-selected" : ""}`}
                            onClick={() => {
                              setSelectedProblemId(issue.id);
                              if (issue.file) openFile(issue.file, issue.line);
                            }}
                          >
                            <span className="cw-problem-left">
                              <span
                                className={`material-symbols${issue.severity === "error" || issue.severity === "failed" ? " is-error" : " is-warn"}`}
                                aria-hidden="true"
                              >
                                {issue.severity === "error" || issue.severity === "failed" ? "error" : "warning"}
                              </span>
                              <b>{issue.title}:</b>
                              <span className="cw-problem-msg">{issue.message}</span>
                            </span>
                            {issue.file && (
                              <code>
                                {issue.file}
                                {issue.line ? `:${issue.line}` : ""}
                              </code>
                            )}
                          </button>
                        ))
                      ) : warnings.length > 0 ? (
                        warnings.map((warning, index) => {
                          const rowId = `note-${index}`;
                          return (
                            <button
                              key={rowId}
                              type="button"
                              className={`cw-problem-row${selectedProblemId === rowId ? " is-selected" : ""}`}
                              onClick={() => setSelectedProblemId(rowId)}
                            >
                              <span className="cw-problem-left">
                                <span className="material-symbols is-warn" aria-hidden="true">info</span>
                                <b>Generation note:</b>
                                <span className="cw-problem-msg">{warning}</span>
                              </span>
                              <span className="cw-problem-meta">Version {activeVersionNumber}</span>
                            </button>
                          );
                        })
                      ) : (
                        <div className="cw-bp-empty">
                          No generation notes recorded for Version {activeVersionNumber}. Static code checks have not run yet (planned for Stage 6).
                        </div>
                      )}
                    </div>
                  )}

                  {/* OUTPUT PANEL (V6 - 04b) */}
                  {bottomTab === "output" && (
                    <div role="tabpanel" aria-labelledby="bp-tab-output" className="cw-output">
                      <div className="cw-log-row">
                        <span className="cw-log-time">{new Date(activeVersion.createdAt).toLocaleTimeString()}</span>
                        <span className="cw-log-level">INFO</span>
                        <span>
                          Codegen: Generated {fileNames.length} deterministic files for package{" "}
                          <code>{versionOptions.packageName}</code> from{" "}
                          <code>{activeVersion.sourceFilename ?? project.filename ?? "OpenAPI file"}</code>{" "}
                          (default timeout {versionOptions.timeoutSeconds}s).
                        </span>
                      </div>
                      {warnings.map((warning, index) => (
                        <div className="cw-log-row" key={index}>
                          <span className="cw-log-time">{new Date(activeVersion.createdAt).toLocaleTimeString()}</span>
                          <span className="cw-log-level is-warn">NOTE</span>
                          <span>{warning}</span>
                        </div>
                      ))}
                      <div className="cw-log-row">
                        <span className="cw-log-time">{new Date(activeVersion.createdAt).toLocaleTimeString()}</span>
                        <span className="cw-log-level">INFO</span>
                        <span>
                          Source SHA-256: <code>{activeVersion.sourceDigest ?? "not recorded"}</code>
                        </span>
                      </div>
                      <div className="cw-log-row">
                        <span className="cw-log-time">{latestValidation ? new Date(latestValidation.createdAt).toLocaleTimeString() : "—"}</span>
                        <span className={`cw-log-level${latestValidation ? (validationErrorCount ? " is-error" : validationWarnCount ? " is-warn" : " is-pass") : " is-muted"}`}>
                          {latestValidation ? (validationErrorCount ? "FAIL" : validationWarnCount ? "WARN" : "PASS") : "INFO"}
                        </span>
                        <span>
                          {latestValidation
                            ? `Static validation (Version ${activeVersionNumber}): ${validationPassedCount} passed, ${validationWarnCount} warning${validationWarnCount === 1 ? "" : "s"}, ${validationErrorCount} failed, ${validationNotRunCount} not run.`
                            : "Validation checks: Not run yet. Run checks from Code Health or the Validation Report."}
                          {" "}No generated Python was executed and no live provider call was made.
                        </span>
                      </div>
                    </div>
                  )}

                  {/* RESTRICTED TERMINAL PANEL (V6 - 04c) */}
                  {bottomTab === "terminal" && (
                    <div role="tabpanel" aria-labelledby="bp-tab-terminal" className="cw-terminal">
                      <div className="cw-terminal-bar">
                        <div className="cw-terminal-notice">
                          <span className="cw-sandbox-pill">Restricted · Read-only</span>
                          <span>Predefined app actions only · No arbitrary shell commands or generated code execution</span>
                        </div>
                        <div className="cw-terminal-chips">
                          <button type="button" className="cw-cmd-chip" onClick={() => runPredefinedAction("manifest")}>
                            inspect manifest
                          </button>
                          <button type="button" className="cw-cmd-chip" onClick={() => runPredefinedAction("operations")}>
                            list included-operations
                          </button>
                          <button type="button" className="cw-cmd-chip" onClick={() => runPredefinedAction("metadata")}>
                            inspect generation-metadata
                          </button>
                          <button type="button" className="cw-cmd-chip" onClick={() => runPredefinedAction("notes")}>
                            show generation-notes
                          </button>
                          {terminalLog.length > 0 && (
                            <button type="button" className="cw-cmd-chip is-clear" onClick={() => setTerminalLog([])}>
                              clear
                            </button>
                          )}
                        </div>
                      </div>

                      <div className="cw-terminal-output" aria-live="polite">
                        {terminalLog.length === 0 ? (
                          <div className="cw-term-placeholder">
                            Select a predefined inspection action above to query Version {activeVersionNumber} metadata locally.
                          </div>
                        ) : (
                          terminalLog.map((entry) => (
                            <div key={entry.id} className="cw-term-entry">
                              <div className="cw-term-cmd">
                                <span>$</span> {entry.command}
                              </div>
                              {entry.lines.map((line, i) => (
                                <div key={i} className={`cw-term-line${entry.tone ? ` is-${entry.tone}` : ""}`}>
                                  {line}
                                </div>
                              ))}
                            </div>
                          ))
                        )}
                      </div>
                    </div>
                  )}

                  {/* INCLUDED OPERATIONS SNAPSHOT */}
                  {bottomTab === "operations" && (
                    <div role="tabpanel" aria-labelledby="bp-tab-operations" className="cw-included-list">
                      {included.length ? (
                        included.map((operation) => (
                          <div className="cw-included-row" key={operation.id}>
                            <span className="cfg-method-badge is-get">{operation.method}</span>
                            <code>{operation.path}</code>
                            <span>{operation.summary || "Summary not documented"}</span>
                            <small>Source: {operation.source_reference ?? operation.id}</small>
                          </div>
                        ))
                      ) : (
                        <div className="cw-bp-empty">Operation metadata is not available for this generated version.</div>
                      )}
                    </div>
                  )}
                </div>
              )}
            </div>
          </section>
        </>
      )}
    </section>
  );
}
