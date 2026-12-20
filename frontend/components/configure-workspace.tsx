"use client";

import { useEffect, useMemo, useState } from "react";
import {
  DEFAULT_GENERATION_OPTIONS,
  normalizeGenerationOptions,
  type GenerationOptions,
  type StoredProject,
} from "@/lib/project-store";

export type SchemaContent = { media_type: string | null; schema: unknown; source_reference: string | null };
export type Parameter = {
  name: string;
  in: string;
  required: boolean;
  description: string | null;
  schema: unknown;
  source_reference: string;
  definition_reference: string | null;
};
export type Operation = {
  id: string;
  method: string;
  path: string;
  operation_id: string | null;
  summary: string | null;
  description: string | null;
  tags: string[];
  deprecated: boolean;
  parameters: Parameter[];
  request_body: { description: string | null; required: boolean; content: SchemaContent[]; source_reference: string } | null;
  responses: {
    status_code: string;
    description: string | null;
    content: SchemaContent[];
    headers: { name: string; description: string | null; schema: unknown; source_reference: string }[];
    source_reference: string;
  }[];
  pagination: {
    documented: boolean;
    status: string;
    parameters: Parameter[];
    response_headers: { name: string; description: string | null }[];
    extensions: Record<string, unknown>;
    source_reference: string | null;
  };
  source_reference: string;
};
export type Catalogue = {
  filename: string;
  specification_version: string;
  api: { title: string | null; description: string | null; version: string | null; documented: Record<string, boolean> };
  servers: { url: string | null; description: string | null; variables: Record<string, unknown>; source_reference: string; protocol_documented?: boolean }[];
  servers_status: string;
  auth_schemes: {
    name: string;
    type: string | null;
    description: string | null;
    in: string | null;
    parameter_name: string | null;
    scheme: string | null;
    bearer_format: string | null;
    open_id_connect_url: string | null;
    scopes: { name: string; description: string; flow: string }[];
    scopes_status: string;
    source_reference: string;
  }[];
  auth_status: string;
  tags: { name: string; description: string | null; source_reference: string }[];
  operations: Operation[];
  operation_count: number;
};

type SubTab = "operations" | "features" | "advanced";
type ViewMode = "grouped" | "flat";

const PAGE_SIZE = 12;
const PACKAGE_NAME_RE = /^[a-z_][a-z0-9_]*$/;
const PYTHON_KEYWORDS = new Set([
  "False", "None", "True", "and", "as", "assert", "async", "await", "break", "class", "continue",
  "def", "del", "elif", "else", "except", "finally", "for", "from", "global", "if", "import",
  "in", "is", "lambda", "nonlocal", "not", "or", "pass", "raise", "return", "try", "while",
  "with", "yield",
]);

const readable = (value: unknown) => JSON.stringify(value, null, 2);

function validatePackageName(raw: string): string | null {
  const value = raw.trim();
  if (!value) return "Package name is required.";
  if (value.length > 64) return "Package name must be 64 characters or fewer.";
  if (!PACKAGE_NAME_RE.test(value)) {
    return "Use lowercase letters, numbers, and underscores, starting with a letter or underscore.";
  }
  if (PYTHON_KEYWORDS.has(value) || (value.startsWith("__") && value.endsWith("__"))) {
    return "Choose a name that is not a Python keyword or reserved dunder identifier.";
  }
  return null;
}

function validateTimeout(raw: string): { value: number | null; error: string | null } {
  const trimmed = raw.trim();
  if (!trimmed) return { value: null, error: "Enter a timeout between 5 and 120 seconds." };
  if (!/^\d+$/.test(trimmed)) return { value: null, error: "Timeout must be a whole number of seconds." };
  const parsed = Number(trimmed);
  if (!Number.isInteger(parsed) || parsed < 5 || parsed > 120) {
    return { value: null, error: "Timeout must be between 5 and 120 seconds." };
  }
  return { value: parsed, error: null };
}

function operationLabel(operation: Operation): string {
  return operation.summary || operation.operation_id || `${operation.method} ${operation.path}`;
}

function primaryTag(operation: Operation): string {
  return operation.tags[0] ?? "Untagged";
}

function DataValue({ value, fallback = "Not documented" }: { value: string | null | undefined; fallback?: string }) {
  return value ? <span>{value}</span> : <span className="unknown-value">{fallback}</span>;
}

function SchemaBlock({ items }: { items: SchemaContent[] }) {
  if (!items.length) return <p className="unknown-value">Schema not documented</p>;
  return (
    <div className="schema-list">
      {items.map((item, index) => (
        <div className="schema-entry" key={`${item.media_type ?? "unknown"}-${index}`}>
          <div className="schema-entry-title">{item.media_type ?? "Media type not documented"}</div>
          <pre className="cfg-code-block">{readable(item.schema)}</pre>
          {item.source_reference && <div className="source-ref">Schema source: <code>{item.source_reference}</code></div>}
        </div>
      ))}
    </div>
  );
}

function OperationDetailsModal({
  operation,
  catalogue,
  onClose,
}: {
  operation: Operation;
  catalogue: Catalogue;
  onClose: () => void;
}) {
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [onClose]);

  const isGet = operation.method === "GET";
  const authSummary = catalogue.auth_schemes.length
    ? catalogue.auth_schemes.map((scheme) => `${scheme.name} (${scheme.type ?? "type not documented"})`).join(", ")
    : "No authentication schemes documented";
  const paginationSummary = operation.pagination.documented
    ? `${operation.pagination.parameters.map((param) => param.name).join(", ") || "Documented extension/headers"}${Object.keys(operation.pagination.extensions).length ? " · explicit x-pagination" : " · no x-pagination mapping"}`
    : "Pagination details not documented";

  return (
    <div
      className="cfg-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="cfg-op-modal-title"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="cfg-modal-card">
        <header className="cfg-modal-header">
          <div className="cfg-modal-heading">
            <div className="cfg-modal-meta">
              <span>OpenAPI tag: {operation.tags.length ? operation.tags.join(", ") : "Untagged"}</span>
              <span aria-hidden="true">·</span>
              <span className={isGet ? "cfg-support-ok" : "cfg-support-muted"}>
                {isGet ? "Supported (Read-only GET)" : "Excluded in MVP (Write/non-GET disabled)"}
              </span>
            </div>
            <h2 id="cfg-op-modal-title">{operationLabel(operation)}</h2>
            <div className="cfg-modal-endpoint">
              <span className={`cfg-method-badge${isGet ? " is-get" : ""}`}>{operation.method}</span>
              <code className="cfg-endpoint-pill">{operation.path}</code>
              {operation.deprecated && <span className="cfg-deprecated-pill">Deprecated</span>}
            </div>
          </div>
          <button
            type="button"
            className="cfg-icon-close"
            aria-label="Close operation details"
            onClick={onClose}
          >
            <span className="material-symbols" aria-hidden="true">close</span>
          </button>
        </header>

        <div className="cfg-modal-body">
          <section className="cfg-modal-section">
            <h3>DESCRIPTION</h3>
            <p><DataValue value={operation.description || operation.summary} /></p>
            <p className="cfg-modal-submeta">
              Operation ID: <DataValue value={operation.operation_id} />
            </p>
          </section>

          <section className="cfg-modal-section">
            <h3>PARAMETERS</h3>
            {operation.parameters.length ? (
              <ul className="cfg-param-list">
                {operation.parameters.map((parameter) => (
                  <li key={`${parameter.in}-${parameter.name}`}>
                    <div className="cfg-param-row">
                      <code>{parameter.name}</code>
                      <span>{parameter.in} · {parameter.required ? "required" : "optional"}</span>
                    </div>
                    {parameter.description && <p>{parameter.description}</p>}
                    {parameter.schema !== undefined && parameter.schema !== null && (
                      <pre className="cfg-code-block">{readable(parameter.schema)}</pre>
                    )}
                    <span className="source-ref">Source: <code>{parameter.source_reference}</code></span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="unknown-value">No path, query, or header parameters documented.</p>
            )}
          </section>

          {operation.request_body && (
            <section className="cfg-modal-section">
              <h3>REQUEST BODY</h3>
              <p>
                {operation.request_body.description ?? "Description not documented"}
                {operation.request_body.required ? " · required" : " · optional"}
              </p>
              <SchemaBlock items={operation.request_body.content} />
              <span className="source-ref">Source: <code>{operation.request_body.source_reference}</code></span>
            </section>
          )}

          <section className="cfg-modal-section">
            <h3>RESPONSE SCHEMA</h3>
            {operation.responses.length ? (
              operation.responses.map((response) => (
                <div className="cfg-response-entry" key={response.status_code}>
                  <div className="cfg-response-title">
                    <b>{response.status_code}</b>
                    <span>{response.description ?? "Description not documented"}</span>
                  </div>
                  <SchemaBlock items={response.content} />
                  {response.headers.map((header) => (
                    <p key={header.name}>
                      <code>{header.name}</code>: {header.description ?? "Description not documented"}
                    </p>
                  ))}
                  <span className="source-ref">Response source: <code>{response.source_reference}</code></span>
                </div>
              ))
            ) : (
              <p className="unknown-value">Responses not documented.</p>
            )}
          </section>

          <section className="cfg-modal-section">
            <h3>AUTHENTICATION &amp; PAGINATION</h3>
            <p>{authSummary}</p>
            <p className="cfg-modal-submeta">{paginationSummary}</p>
            {operation.pagination.source_reference && (
              <span className="source-ref">Source: <code>{operation.pagination.source_reference}</code></span>
            )}
          </section>

          <section className="cfg-modal-section">
            <h3>DOCUMENTATION SOURCE</h3>
            <div className="cfg-source-line">
              <span className="material-symbols" aria-hidden="true">description</span>
              <span>
                {catalogue.filename} · OpenAPI/Swagger {catalogue.specification_version} · <code>{operation.source_reference}</code>
              </span>
            </div>
          </section>
        </div>

        <footer className="cfg-modal-footer">
          <span>Closing preserves your current filters and selected operations.</span>
          <button type="button" className="secondary-button" onClick={onClose}>Close</button>
        </footer>
      </div>
    </div>
  );
}

function ReplaceSpecConfirmModal({
  filename,
  hasExistingVersions,
  onCancel,
  onConfirm,
}: {
  filename: string;
  hasExistingVersions: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") onCancel();
    }
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [onCancel]);

  return (
    <div
      className="cfg-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="cfg-replace-modal-title"
      onClick={(event) => {
        if (event.target === event.currentTarget) onCancel();
      }}
    >
      <div className="cfg-modal-card cfg-modal-card-sm">
        <header className="cfg-modal-header">
          <div className="cfg-modal-heading">
            <div className="cfg-modal-meta"><span>CONFIRM ACTION</span></div>
            <h2 id="cfg-replace-modal-title">Replace OpenAPI specification?</h2>
          </div>
          <button type="button" className="cfg-icon-close" aria-label="Cancel replacement" onClick={onCancel}>
            <span className="material-symbols" aria-hidden="true">close</span>
          </button>
        </header>
        <div className="cfg-modal-body">
          <section className="cfg-modal-section">
            <p>
              You are about to replace <code>{filename}</code> with a new OpenAPI or Swagger file.
            </p>
            <ul className="cfg-confirm-list">
              <li>Discovered operations and metadata will update after validation succeeds.</li>
              <li>Any selected operations that do not exist in the new specification will be dropped from the active selection.</li>
              {hasExistingVersions && <li>Previously generated versions remain preserved and unchanged in Code.</li>}
            </ul>
          </section>
        </div>
        <footer className="cfg-modal-footer">
          <button type="button" className="secondary-button" onClick={onCancel}>Cancel</button>
          <button type="button" className="primary-button" onClick={onConfirm}>
            Continue to upload
            <span className="material-symbols" aria-hidden="true">upload_file</span>
          </button>
        </footer>
      </div>
    </div>
  );
}

export default function ConfigureWorkspace({
  projectId,
  projectName,
  catalogue,
  selected,
  generationOptions,
  generationVersions,
  needsSourceRefresh,
  generationBusy,
  downloadBusy,
  pendingSelectionWrites,
  onToggleOperation,
  onSetSelection,
  onUpdateOptions,
  onOptionsValidityChange,
  onDownloadLatest,
  onRegenerate,
  onConfirmReplaceSpec,
}: {
  projectId: string | null;
  projectName: string;
  catalogue: Catalogue;
  selected: Set<string>;
  generationOptions: GenerationOptions;
  generationVersions: StoredProject["generationVersions"];
  needsSourceRefresh: boolean;
  generationBusy: boolean;
  downloadBusy: boolean;
  pendingSelectionWrites: number;
  onToggleOperation: (id: string) => void;
  onSetSelection: (next: Set<string>) => void;
  onUpdateOptions: (next: GenerationOptions) => void;
  onOptionsValidityChange: (valid: boolean) => void;
  onDownloadLatest: () => void;
  onRegenerate: () => void;
  onConfirmReplaceSpec: () => void;
}) {
  const [subTab, setSubTab] = useState<SubTab>("operations");
  const [viewMode, setViewMode] = useState<ViewMode>("grouped");
  const [search, setSearch] = useState("");
  const [methodFilter, setMethodFilter] = useState("ALL");
  const [tagFilter, setTagFilter] = useState("ALL");
  const [page, setPage] = useState(1);
  const [collapsedTags, setCollapsedTags] = useState<Set<string>>(new Set());
  const [activeOperation, setActiveOperation] = useState<Operation | null>(null);
  const [replaceConfirmOpen, setReplaceConfirmOpen] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(
    () =>
      generationOptions.packageName !== DEFAULT_GENERATION_OPTIONS.packageName ||
      generationOptions.timeoutSeconds !== DEFAULT_GENERATION_OPTIONS.timeoutSeconds,
  );
  const [packageNameInput, setPackageNameInput] = useState(generationOptions.packageName);
  const [timeoutInput, setTimeoutInput] = useState(String(generationOptions.timeoutSeconds));

  useEffect(() => {
    setPackageNameInput(generationOptions.packageName);
  }, [generationOptions.packageName]);

  useEffect(() => {
    setTimeoutInput(String(generationOptions.timeoutSeconds));
  }, [generationOptions.timeoutSeconds]);

  const packageNameError = validatePackageName(packageNameInput);
  const timeoutValidation = validateTimeout(timeoutInput);
  const optionsValid = !packageNameError && !timeoutValidation.error;

  useEffect(() => {
    onOptionsValidityChange(optionsValid);
  }, [optionsValid, onOptionsValidityChange]);

  const availableMethods = useMemo(() => {
    const present = new Set(catalogue.operations.map((operation) => operation.method));
    return ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD", "TRACE"].filter((method) =>
      present.has(method),
    );
  }, [catalogue.operations]);

  const hasUntagged = useMemo(
    () => catalogue.operations.some((operation) => operation.tags.length === 0),
    [catalogue.operations],
  );

  const filteredOperations = useMemo(() => {
    const term = search.trim().toLowerCase();
    return catalogue.operations.filter((operation) => {
      if (methodFilter !== "ALL" && operation.method !== methodFilter) return false;
      if (tagFilter === "__UNTAGGED__" && operation.tags.length > 0) return false;
      if (tagFilter !== "ALL" && tagFilter !== "__UNTAGGED__" && !operation.tags.includes(tagFilter)) return false;
      if (!term) return true;
      const haystack = [
        operation.summary,
        operation.operation_id,
        operation.path,
        operation.method,
        operation.description,
        ...operation.tags,
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return haystack.includes(term);
    });
  }, [catalogue.operations, search, methodFilter, tagFilter]);

  const totalPages = Math.max(1, Math.ceil(filteredOperations.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages);
  const pageStart = (safePage - 1) * PAGE_SIZE;
  const pageItems = filteredOperations.slice(pageStart, pageStart + PAGE_SIZE);

  const groupedPageItems = useMemo(() => {
    const groups = new Map<string, Operation[]>();
    for (const operation of pageItems) {
      const tag = primaryTag(operation);
      const list = groups.get(tag) ?? [];
      list.push(operation);
      groups.set(tag, list);
    }
    return [...groups.entries()];
  }, [pageItems]);

  const eligibleGetOperations = useMemo(
    () => catalogue.operations.filter((operation) => operation.method === "GET"),
    [catalogue.operations],
  );
  const selectedGetIds = useMemo(
    () => eligibleGetOperations.filter((operation) => selected.has(operation.id)).map((operation) => operation.id).sort(),
    [eligibleGetOperations, selected],
  );
  const selectedGetCount = selectedGetIds.length;
  const selectedNonGetCount = selected.size - selectedGetCount;

  const latestVersion = generationVersions.at(-1) ?? null;
  const latestVersionNumber = generationVersions.length;
  const differsFromLatest = useMemo(() => {
    if (!latestVersion) return false;
    const generatedIds = [...(latestVersion.operationIds ?? [])].sort();
    const opsMatch =
      selectedGetIds.length === generatedIds.length &&
      selectedGetIds.every((id, index) => id === generatedIds[index]);
    const latestOptions = normalizeGenerationOptions(latestVersion.options);
    const currentOptions = normalizeGenerationOptions(generationOptions);
    const optionsMatch =
      latestOptions.includeReadme === currentOptions.includeReadme &&
      latestOptions.includeEnvExample === currentOptions.includeEnvExample &&
      latestOptions.packageName === currentOptions.packageName &&
      latestOptions.timeoutSeconds === currentOptions.timeoutSeconds;
    return !opsMatch || !optionsMatch;
  }, [latestVersion, selectedGetIds, generationOptions]);

  const enabledFeatureCount =
    3 + // Required: API client, Authentication scaffolding, Error handling (basic)
    (generationOptions.includeEnvExample ? 1 : 0) +
    (generationOptions.includeReadme ? 1 : 0);

  function selectFilteredGets() {
    const next = new Set(selected);
    for (const operation of filteredOperations) {
      if (operation.method === "GET") next.add(operation.id);
    }
    onSetSelection(next);
  }

  function clearSelection() {
    onSetSelection(new Set());
  }

  function selectAllGetInTag(tag: string) {
    const next = new Set(selected);
    for (const operation of catalogue.operations) {
      if (operation.method === "GET" && primaryTag(operation) === tag) {
        next.add(operation.id);
      }
    }
    onSetSelection(next);
  }

  function toggleTagCollapse(tag: string) {
    setCollapsedTags((prev) => {
      const next = new Set(prev);
      if (next.has(tag)) next.delete(tag);
      else next.add(tag);
      return next;
    });
  }

  function handlePackageNameChange(value: string) {
    setPackageNameInput(value);
    if (!validatePackageName(value)) {
      onUpdateOptions({ ...generationOptions, packageName: value.trim() });
    }
  }

  function handleTimeoutChange(value: string) {
    setTimeoutInput(value);
    const check = validateTimeout(value);
    if (!check.error && check.value !== null) {
      onUpdateOptions({ ...generationOptions, timeoutSeconds: check.value });
    }
  }

  function renderOperationRow(operation: Operation) {
    const isGet = operation.method === "GET";
    const isChecked = selected.has(operation.id);
    const toggleDisabled = !isGet && !isChecked;
    return (
      <tr
        key={operation.source_reference}
        className={`cfg-op-row${!isGet ? " is-write" : ""}${isChecked && isGet ? " is-selected" : ""}`}
        onClick={() => setActiveOperation(operation)}
      >
        <td
          className="cfg-col-check"
          onClick={(event) => event.stopPropagation()}
        >
          <input
            type="checkbox"
            checked={isChecked}
            disabled={toggleDisabled}
            aria-label={`${isChecked ? "Deselect" : "Select"} ${operation.method} ${operation.path}`}
            title={
              !isGet
                ? isChecked
                  ? "Legacy non-GET selection; uncheck or use Clear to remove"
                  : "Write/non-GET operations are excluded in this read-only MVP"
                : undefined
            }
            onChange={() => onToggleOperation(operation.id)}
          />
        </td>
        <td className="cfg-col-op">
          <span className="cfg-op-title">{operationLabel(operation)}</span>
          {operation.deprecated && <span className="cfg-deprecated-pill">Deprecated</span>}
        </td>
        <td className="cfg-col-method">
          <span className={`cfg-method-badge${isGet ? " is-get" : ""}`}>{operation.method}</span>
        </td>
        <td className="cfg-col-path">
          <code>{operation.path}</code>
        </td>
        <td className="cfg-col-desc">
          <span className="cfg-op-desc">
            {operation.description || operation.summary || "Not documented"}
          </span>
        </td>
        <td className="cfg-col-status">
          {!isGet ? (
            <span className="cfg-status-muted">Read-only MVP</span>
          ) : operation.pagination.documented ? (
            <span className="cfg-status-note">Pagination documented</span>
          ) : null}
        </td>
      </tr>
    );
  }

  return (
    <div className="cfg-workspace">
      {/* Project Header matching V6 Screen 06 */}
      <section className="cfg-header">
        <div className="cfg-header-copy">
          <div className="cfg-header-title-row">
            <h1>{projectName || catalogue.api.title || "API Project"}</h1>
            {generationVersions.length > 0 && (
              <span className="cfg-generated-pill" role="status">
                <span className="material-symbols" aria-hidden="true">check_circle</span>
                Generated
              </span>
            )}
          </div>
          <p className="cfg-header-subtitle">
            {catalogue.api.title || catalogue.filename}
            {catalogue.api.version ? ` · v${catalogue.api.version}` : ""}
            {` · ${catalogue.operation_count} operation${catalogue.operation_count === 1 ? "" : "s"} discovered · Only read-only GET operations are selectable in MVP`}
          </p>
        </div>

        <div className="cfg-header-actions">
          {differsFromLatest && (
            <span className="cfg-diff-pill" role="status">
              <i aria-hidden="true" />
              Differs from Version {latestVersionNumber}
            </span>
          )}
          {projectId && (
            <>
              <button
                type="button"
                className="secondary-button"
                onClick={onDownloadLatest}
                disabled={!generationVersions.length || downloadBusy}
                title={!generationVersions.length ? "Generate a package before downloading" : undefined}
              >
                <span className="material-symbols" aria-hidden="true">download</span>
                {downloadBusy ? "Preparing ZIP…" : "Download Code"}
              </button>
              <button
                type="button"
                className="primary-button"
                onClick={onRegenerate}
                disabled={
                  generationBusy ||
                  downloadBusy ||
                  pendingSelectionWrites > 0 ||
                  selectedGetCount === 0 ||
                  !optionsValid ||
                  needsSourceRefresh
                }
                title={
                  needsSourceRefresh
                    ? "Replace the OpenAPI specification to enable regeneration"
                    : selectedGetCount === 0
                      ? "Select at least one eligible GET operation to regenerate"
                      : !optionsValid
                        ? "Fix invalid settings in Advanced Settings before regenerating"
                        : undefined
                }
              >
                <span className="material-symbols" aria-hidden="true">auto_awesome</span>
                {generationBusy ? "Regenerating…" : "Regenerate Code"}
              </button>
            </>
          )}
        </div>
      </section>

      {needsSourceRefresh && (
        <div className="cfg-source-alert" role="alert">
          <span className="material-symbols" aria-hidden="true">warning</span>
          <div>
            <b>OpenAPI source needs re-upload</b>
            <p>This project predates source-specification storage. Replace the OpenAPI file once to re-enable regeneration.</p>
          </div>
          <button
            type="button"
            className="secondary-button"
            onClick={() => setReplaceConfirmOpen(true)}
          >
            <span className="material-symbols" aria-hidden="true">upload_file</span>
            Replace specification
          </button>
        </div>
      )}

      {/* Secondary Configuration Navigation (V6 segmented control) */}
      <div className="cfg-subnav-row">
        <div role="tablist" aria-label="Configuration sections" className="cfg-subtabs">
          <button
            type="button"
            role="tab"
            id="subtab-operations"
            aria-selected={subTab === "operations"}
            aria-controls="panel-operations"
            className={`cfg-subtab${subTab === "operations" ? " active" : ""}`}
            onClick={() => setSubTab("operations")}
          >
            <span className="material-symbols" aria-hidden="true">api</span>
            <span>API Operations</span>
            <span className="cfg-subtab-badge">{selectedGetCount}</span>
          </button>
          <button
            type="button"
            role="tab"
            id="subtab-features"
            aria-selected={subTab === "features"}
            aria-controls="panel-features"
            className={`cfg-subtab${subTab === "features" ? " active" : ""}`}
            onClick={() => setSubTab("features")}
          >
            <span className="material-symbols" aria-hidden="true">extension</span>
            <span>Code Features</span>
            <span className="cfg-subtab-badge">{enabledFeatureCount}/9</span>
          </button>
          <button
            type="button"
            role="tab"
            id="subtab-advanced"
            aria-selected={subTab === "advanced"}
            aria-controls="panel-advanced"
            className={`cfg-subtab${subTab === "advanced" ? " active" : ""}`}
            onClick={() => setSubTab("advanced")}
          >
            <span className="material-symbols" aria-hidden="true">tune</span>
            <span>Advanced Settings</span>
          </button>
        </div>

        <div className="cfg-subnav-meta">
          <span className="cfg-spec-pill" title={`Specification file: ${catalogue.filename}`}>
            <span className="material-symbols" aria-hidden="true">description</span>
            <code>{catalogue.filename}</code>
          </span>
          {projectId && (
            <button
              type="button"
              className="cfg-replace-link"
              onClick={() => setReplaceConfirmOpen(true)}
            >
              <span className="material-symbols" aria-hidden="true">upload_file</span>
              Replace specification
            </button>
          )}
        </div>
      </div>

      {/* SUB-TAB 1: API OPERATIONS */}
      {subTab === "operations" && (
        <section id="panel-operations" role="tabpanel" aria-labelledby="subtab-operations" className="cfg-panel">
          <div className="cfg-panel-header">
            <div className="cfg-panel-title-group">
              <h2>API Operations</h2>
              <span className="cfg-mono-muted">{catalogue.operation_count} discovered</span>
              <span className="cfg-count-pill">{selectedGetCount} selected</span>
            </div>

            <div className="cfg-panel-controls">
              <div role="tablist" aria-label="Operations browsing mode" className="cfg-view-switcher">
                <button
                  type="button"
                  role="tab"
                  aria-selected={viewMode === "grouped"}
                  className={viewMode === "grouped" ? "active" : ""}
                  onClick={() => setViewMode("grouped")}
                >
                  Grouped view
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={viewMode === "flat"}
                  className={viewMode === "flat" ? "active" : ""}
                  onClick={() => setViewMode("flat")}
                >
                  All operations
                </button>
              </div>
              <button
                type="button"
                className="cfg-small-btn"
                onClick={selectFilteredGets}
                disabled={filteredOperations.every((operation) => operation.method !== "GET")}
              >
                Select filtered
              </button>
              <button
                type="button"
                className="cfg-small-btn muted"
                onClick={clearSelection}
                disabled={selected.size === 0}
              >
                Clear
              </button>
            </div>
          </div>

          <div className="cfg-filter-bar">
            <div className="cfg-search-wrap">
              <span className="material-symbols" aria-hidden="true">search</span>
              <label className="sr-only" htmlFor="ops-search">Search operations</label>
              <input
                id="ops-search"
                type="search"
                value={search}
                placeholder="Search operation name, endpoint path, or description..."
                onChange={(event) => {
                  setSearch(event.target.value);
                  setPage(1);
                }}
              />
            </div>

            <select
              id="ops-method-filter"
              aria-label="Filter by HTTP method"
              value={methodFilter}
              onChange={(event) => {
                setMethodFilter(event.target.value);
                setPage(1);
              }}
            >
              <option value="ALL">All methods</option>
              {availableMethods.map((method) => (
                <option key={method} value={method}>
                  {method === "GET" ? "GET (Read-only)" : `${method} (Write · Disabled)`}
                </option>
              ))}
            </select>

            <select
              id="ops-category-filter"
              aria-label="Filter by OpenAPI tag"
              value={tagFilter}
              onChange={(event) => {
                setTagFilter(event.target.value);
                setPage(1);
              }}
            >
              <option value="ALL">
                All OpenAPI tags ({catalogue.tags.length + (hasUntagged ? 1 : 0)})
              </option>
              {catalogue.tags.map((tag) => (
                <option key={tag.name} value={tag.name}>{tag.name}</option>
              ))}
              {hasUntagged && <option value="__UNTAGGED__">Untagged</option>}
            </select>
          </div>

          <div className="cfg-table-wrap">
            <table className="cfg-ops-table">
              <thead>
                <tr>
                  <th className="cfg-col-check"><span className="sr-only">Select</span></th>
                  <th>Operation</th>
                  <th className="cfg-col-method">Method</th>
                  <th>Endpoint</th>
                  <th>Description</th>
                  <th className="cfg-col-status">Notes</th>
                </tr>
              </thead>
              <tbody>
                {catalogue.operation_count === 0 ? (
                  <tr>
                    <td colSpan={6} className="cfg-empty-cell">
                      This specification is valid, but it does not document any HTTP operations under paths.
                    </td>
                  </tr>
                ) : pageItems.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="cfg-empty-cell">
                      No operations match your filters.
                    </td>
                  </tr>
                ) : viewMode === "flat" ? (
                  pageItems.map(renderOperationRow)
                ) : (
                  groupedPageItems.flatMap(([tag, items]) => {
                    const allGetInTag = catalogue.operations.filter(
                      (operation) => operation.method === "GET" && primaryTag(operation) === tag,
                    );
                    const selGetInTag = allGetInTag.filter((operation) => selected.has(operation.id)).length;
                    const isCollapsed = collapsedTags.has(tag);
                    return [
                      <tr key={`group-${tag}`} className="cfg-group-row">
                        <td colSpan={6}>
                          <div className="cfg-group-bar">
                            <button
                              type="button"
                              className="cfg-group-toggle"
                              aria-expanded={!isCollapsed}
                              onClick={() => toggleTagCollapse(tag)}
                            >
                              <span className="material-symbols" aria-hidden="true">
                                {isCollapsed ? "chevron_right" : "expand_more"}
                              </span>
                              <b>{tag}</b>
                              <span>OpenAPI tag · {selGetInTag}/{allGetInTag.length} GET selected</span>
                            </button>
                            {allGetInTag.length > 0 && (
                              <button
                                type="button"
                                className="cfg-link-btn"
                                onClick={() => selectAllGetInTag(tag)}
                              >
                                Select all GET in tag
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>,
                      ...(isCollapsed ? [] : items.map(renderOperationRow)),
                    ];
                  })
                )}
              </tbody>
            </table>
          </div>

          <footer className="cfg-panel-footer">
            <span>
              Showing {filteredOperations.length ? pageStart + 1 : 0}–
              {Math.min(pageStart + PAGE_SIZE, filteredOperations.length)} of {filteredOperations.length} operations
              {selectedNonGetCount > 0 ? ` · ${selectedNonGetCount} legacy non-GET selected (excluded from generation)` : ""}
            </span>
            <div className="cfg-pagination">
              <button
                type="button"
                className="cfg-small-btn"
                disabled={safePage <= 1}
                onClick={() => setPage((value) => Math.max(1, value - 1))}
              >
                Previous
              </button>
              <span className="cfg-page-num">Page {safePage} of {totalPages}</span>
              <button
                type="button"
                className="cfg-small-btn"
                disabled={safePage >= totalPages}
                onClick={() => setPage((value) => Math.min(totalPages, value + 1))}
              >
                Next
              </button>
            </div>
          </footer>
        </section>
      )}

      {/* SUB-TAB 2: CODE FEATURES */}
      {subTab === "features" && (
        <section id="panel-features" role="tabpanel" aria-labelledby="subtab-features" className="cfg-panel">
          <div className="cfg-panel-header">
            <div className="cfg-panel-stack">
              <h2>Code Features</h2>
              <p>Supporting capabilities included in the generated Python package. Required core modules are always included.</p>
            </div>
            <span className="cfg-count-pill">{enabledFeatureCount} of 9 enabled</span>
          </div>

          <div className="cfg-feature-list">
            <label className="cfg-feature-row is-locked">
              <span className="cfg-feature-main">
                <input type="checkbox" checked disabled />
                <span>
                  <b>API client</b>
                  <small>Synchronous <code>httpx.Client</code> class with base URL, context manager, and method wrappers for selected GET operations.</small>
                </span>
              </span>
              <span className="cfg-chip is-required">Required</span>
            </label>

            <label className="cfg-feature-row is-locked">
              <span className="cfg-feature-main">
                <input type="checkbox" checked disabled />
                <span>
                  <b>Authentication scaffolding</b>
                  <small>Reads documented API key, bearer, basic, or OAuth placeholder tokens from environment variables at runtime. OAuth token exchange is not implemented.</small>
                </span>
              </span>
              <span className="cfg-chip is-required">Required</span>
            </label>

            <label className="cfg-feature-row is-unavailable">
              <span className="cfg-feature-main">
                <input type="checkbox" checked={false} disabled />
                <span>
                  <b>Pagination (automatic cursor iteration)</b>
                  <small>Automatic <code>page_token</code> iteration is planned. Currently, a generic helper (<code>pagination.py</code>) is emitted only when the spec defines an explicit <code>x-pagination</code> object.</small>
                </span>
              </span>
              <span className="cfg-chip is-planned">Conditional</span>
            </label>

            <label className="cfg-feature-row is-unavailable">
              <span className="cfg-feature-main">
                <input type="checkbox" checked={false} disabled />
                <span>
                  <b>Retry and rate-limit handling</b>
                  <small>Exponential backoff on HTTP 429/5xx responses with <code>Retry-After</code> header support is not yet implemented.</small>
                </span>
              </span>
              <span className="cfg-chip is-planned">Planned</span>
            </label>

            <label className="cfg-feature-row is-locked">
              <span className="cfg-feature-main">
                <input type="checkbox" checked disabled />
                <span>
                  <b>Error handling</b>
                  <small>Always includes base <code>IntegrationAPIError</code> and <code>MissingCredentialsError</code> exceptions. Status-code exception hierarchies and payload parsing are planned.</small>
                </span>
              </span>
              <span className="cfg-chip is-required">Required</span>
            </label>

            <label className="cfg-feature-row is-unavailable">
              <span className="cfg-feature-main">
                <input type="checkbox" checked={false} disabled />
                <span>
                  <b>Structured logging</b>
                  <small>JSON request/response metadata logging with header redaction is planned. Basic text request/error logging is currently built into <code>client.py</code>.</small>
                </span>
              </span>
              <span className="cfg-chip is-planned">Planned</span>
            </label>

            <label className="cfg-feature-row is-interactive">
              <span className="cfg-feature-main">
                <input
                  type="checkbox"
                  checked={generationOptions.includeEnvExample}
                  onChange={(event) =>
                    onUpdateOptions({ ...generationOptions, includeEnvExample: event.target.checked })
                  }
                />
                <span>
                  <b>Environment configuration (<code>.env.example</code>)</b>
                  <small>Generates <code>.env.example</code> with base URL, default timeout, and auth variable placeholders without hardcoded secrets. The package reads environment variables directly and does not auto-load <code>.env</code> files.</small>
                </span>
              </span>
              <span className="cfg-chip">Default</span>
            </label>

            <label className="cfg-feature-row is-interactive">
              <span className="cfg-feature-main">
                <input
                  type="checkbox"
                  checked={generationOptions.includeReadme}
                  onChange={(event) =>
                    onUpdateOptions({ ...generationOptions, includeReadme: event.target.checked })
                  }
                />
                <span>
                  <b>README and setup guide</b>
                  <small>Generates <code>README.md</code> with installation steps, environment variable instructions, usage snippets, included operations, and warnings. Warnings remain visible in Code → Generation output when disabled.</small>
                </span>
              </span>
              <span className="cfg-chip">Default</span>
            </label>

            <label className="cfg-feature-row is-unavailable">
              <span className="cfg-feature-main">
                <input type="checkbox" checked={false} disabled />
                <span>
                  <b>Optional mock tests</b>
                  <small>Pytest unit and contract test suite generation using deterministic OpenAPI mock payloads is planned for a later stage.</small>
                </span>
              </span>
              <span className="cfg-chip is-planned">Planned · Stage 7</span>
            </label>
          </div>
        </section>
      )}

      {/* SUB-TAB 3: ADVANCED SETTINGS */}
      {subTab === "advanced" && (
        <section id="panel-advanced" role="tabpanel" aria-labelledby="subtab-advanced" className="cfg-panel">
          <div className="cfg-panel-header">
            <div className="cfg-panel-stack">
              <h2>Advanced Settings</h2>
              <p>Language target, output behavior, and package defaults for the generated Python output.</p>
            </div>
          </div>

          <div className="cfg-advanced-body">
            <div className="cfg-settings-grid">
              <label className="cfg-field">
                <span>Programming language</span>
                <select value="python" disabled aria-readonly="true">
                  <option value="python">Python 3.10+ (MVP)</option>
                  <option value="typescript" disabled>TypeScript 5.x (Unavailable in MVP)</option>
                </select>
                <small>Only Python output is generated in this MVP.</small>
              </label>

              <label className="cfg-field">
                <span>Output format</span>
                <select value="json" disabled aria-readonly="true">
                  <option value="json">JSON / raw response default</option>
                  <option value="pydantic" disabled>Pydantic v2 Models (Planned)</option>
                  <option value="dataclasses" disabled>Typed Dataclasses (Planned)</option>
                </select>
                <small>Returns parsed JSON, text, bytes, or <code>None</code> by documented media type.</small>
              </label>

              <label className="cfg-field">
                <span>Retry configuration</span>
                <select value="none" disabled aria-readonly="true">
                  <option value="none">Disabled (fail fast)</option>
                  <option value="exp-3" disabled>Exponential backoff max 3 (Planned)</option>
                  <option value="exp-5" disabled>Exponential backoff max 5 (Planned)</option>
                </select>
                <small>Automatic retries on 429/5xx are not yet generated.</small>
              </label>
            </div>

            <div className="cfg-advanced-collapse">
              <button
                type="button"
                id="adv-settings-btn"
                className="cfg-collapse-trigger"
                aria-expanded={advancedOpen}
                aria-controls="adv-settings-panel"
                onClick={() => setAdvancedOpen((open) => !open)}
              >
                <span className="cfg-collapse-label">
                  <span className="material-symbols" aria-hidden="true">settings_applications</span>
                  <span>Additional package options (Package name, Request timeout, HTTP transport)</span>
                </span>
                <span className="material-symbols" aria-hidden="true">
                  {advancedOpen ? "expand_more" : "chevron_right"}
                </span>
              </button>

              {advancedOpen && (
                <div id="adv-settings-panel" className="cfg-collapse-panel">
                  <label className="cfg-field">
                    <span>Package name</span>
                    <input
                      type="text"
                      value={packageNameInput}
                      aria-invalid={Boolean(packageNameError)}
                      onChange={(event) => handlePackageNameChange(event.target.value)}
                      className="cfg-mono-input"
                      placeholder="integration"
                      autoComplete="off"
                    />
                    {packageNameError ? (
                      <small className="cfg-field-error" role="alert">{packageNameError}</small>
                    ) : (
                      <small>Python directory and import name (default: <code>integration</code>).</small>
                    )}
                  </label>

                  <label className="cfg-field">
                    <span>Request timeout (seconds)</span>
                    <input
                      type="number"
                      min={5}
                      max={120}
                      step={1}
                      value={timeoutInput}
                      aria-invalid={Boolean(timeoutValidation.error)}
                      onChange={(event) => handleTimeoutChange(event.target.value)}
                      className="cfg-mono-input"
                    />
                    {timeoutValidation.error ? (
                      <small className="cfg-field-error" role="alert">{timeoutValidation.error}</small>
                    ) : (
                      <small>Default <code>API_TIMEOUT_SECONDS</code> value (5–120 seconds).</small>
                    )}
                  </label>

                  <label className="cfg-field">
                    <span>HTTP client library</span>
                    <select value="httpx-sync" disabled aria-readonly="true">
                      <option value="httpx-sync">httpx (sync only)</option>
                      <option value="requests" disabled>requests (sync only · Planned)</option>
                    </select>
                    <small>Async <code>httpx.AsyncClient</code> and <code>requests</code> are not yet supported.</small>
                  </label>
                </div>
              )}
            </div>
          </div>
        </section>
      )}

      {/* Feedback banners matching Stage 1 */}
      {selectedGetCount === 0 && (
        <div className="configure-generation-blocked configure-zero-selection" role="status">
          Select at least one eligible GET operation to regenerate a package. Your existing generated versions remain available.
        </div>
      )}
      {pendingSelectionWrites > 0 && (
        <div className="selection-save-status" role="status">
          Saving operation selection before regeneration…
        </div>
      )}

      <div className="cfg-footnote">
        <span>
          Operation details are taken from the uploaded specification. Missing values remain marked as undocumented.
        </span>
        <span>
          {selectedGetCount} of {eligibleGetOperations.length} eligible GET operations selected
          {selectedNonGetCount ? ` · ${selectedNonGetCount} non-GET cannot be generated` : ""}
        </span>
      </div>

      {activeOperation && (
        <OperationDetailsModal
          operation={activeOperation}
          catalogue={catalogue}
          onClose={() => setActiveOperation(null)}
        />
      )}

      {replaceConfirmOpen && (
        <ReplaceSpecConfirmModal
          filename={catalogue.filename}
          hasExistingVersions={generationVersions.length > 0}
          onCancel={() => setReplaceConfirmOpen(false)}
          onConfirm={() => {
            setReplaceConfirmOpen(false);
            onConfirmReplaceSpec();
          }}
        />
      )}
    </div>
  );
}
