"use client";

import { ChangeEvent, FormEvent, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  DEFAULT_GENERATION_OPTIONS,
  getProject,
  normalizeGenerationOptions,
  saveProject,
  updateProject,
  type GenerationOptions,
  type StoredProject,
} from "@/lib/project-store";
import { downloadGenerationZip, generateAndStoreVersion } from "@/lib/generation-actions";
import ConfigureWorkspace, { type Catalogue, type Operation } from "@/components/configure-workspace";

type Stage = "project" | "upload" | "catalogue";

export default function ProjectBuilder({ initialProjectId = null }: { initialProjectId?: string | null }) {
  const router = useRouter();
  const [projectName, setProjectName] = useState("");
  const [requirement, setRequirement] = useState("");
  const [sourceMode, setSourceMode] = useState<"file" | "url">("file");
  const [specUrl, setSpecUrl] = useState("");
  const [stage, setStage] = useState<Stage>("project");
  const [projectId, setProjectId] = useState<string | null>(initialProjectId);
  const [loadingProject, setLoadingProject] = useState(Boolean(initialProjectId));
  const [file, setFile] = useState<File | null>(null);
  const [catalogue, setCatalogue] = useState<Catalogue | null>(null);
  const [hasSourceSpec, setHasSourceSpec] = useState(true);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const selectedRef = useRef<Set<string>>(new Set());
  const [generationOptions, setGenerationOptions] = useState<GenerationOptions>(DEFAULT_GENERATION_OPTIONS);
  const [optionsValid, setOptionsValid] = useState(true);
  const [pendingSelectionWrites, setPendingSelectionWrites] = useState(0);
  const selectionWriteQueue = useRef<Promise<void>>(Promise.resolve());
  const [generationBusy, setGenerationBusy] = useState(false);
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [generationVersions, setGenerationVersions] = useState<StoredProject["generationVersions"]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [dragActive, setDragActive] = useState(false);

  useEffect(() => {
    if (!initialProjectId) return;
    let active = true;
    getProject(initialProjectId).then((project) => {
      if (!active) return;
      if (!project) {
        setError("This project could not be found in this browser. Return to Projects or create a new project.");
        setStage("project");
        return;
      }
      setProjectId(project.id);
      setProjectName(project.name);
      setRequirement(project.requirement ?? "");
      setSpecUrl(project.sourceUrl ?? "");
      setCatalogue(project.catalogue as Catalogue | null);
      setHasSourceSpec(Boolean(project.sourceSpecification));
      setSelected(new Set(project.selectedOperationIds));
      selectedRef.current = new Set(project.selectedOperationIds);
      setGenerationOptions(normalizeGenerationOptions(project.generationOptions));
      setGenerationVersions(project.generationVersions ?? []);
      setStage(project.catalogue ? "catalogue" : "upload");
    }).catch((loadError) => {
      if (active) setError(loadError instanceof Error ? loadError.message : "Could not load this local project.");
    }).finally(() => {
      if (active) setLoadingProject(false);
    });
    return () => { active = false; };
  }, [initialProjectId]);

  async function handleProjectSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!projectName.trim()) return;
    if (sourceMode === "file" && !file) {
      setError("Choose an OpenAPI JSON or YAML file first.");
      return;
    }
    if (sourceMode === "url" && !specUrl.trim()) {
      setError("Enter an HTTP or HTTPS URL pointing to an OpenAPI JSON or YAML specification.");
      return;
    }
    setError("");
    setLoading(true);
    let id = projectId ?? crypto.randomUUID();
    try {
      const now = new Date().toISOString();
      const existing = projectId ? await getProject(projectId) : null;
      const project: StoredProject = {
        id, name: projectName.trim(), requirement,
        createdAt: existing?.createdAt ?? now, updatedAt: now,
        stage: existing?.stage ?? "draft", filename: existing?.filename ?? null,
        sourceUrl: sourceMode === "url" ? specUrl.trim() : existing?.sourceUrl ?? null,
        catalogue: existing?.catalogue ?? null,
        sourceSpecification: existing?.sourceSpecification ?? null,
        selectedOperationIds: existing?.selectedOperationIds ?? [],
        generationOptions: existing?.generationOptions,
        generationVersions: existing?.generationVersions ?? [],
        validationRecords: existing?.validationRecords ?? [],
        processingStatus: existing?.processingStatus ?? "idle",
      };
      await saveProject(project);
      setProjectId(id);
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : "Could not save this project locally.");
      setLoading(false);
      return;
    }
    await ingestSpecification(id);
  }

  function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    setFile(event.target.files?.[0] ?? null);
    setError("");
  }

  function handleDrop(event: React.DragEvent<HTMLDivElement>) {
    event.preventDefault();
    event.stopPropagation();
    setDragActive(false);
    const dropped = event.dataTransfer.files?.[0];
    if (!dropped) return;
    const ext = dropped.name.split(".").pop()?.toLowerCase() ?? "";
    if (!["json", "yaml", "yml"].includes(ext)) {
      setError("Unsupported file type. Upload a .json, .yaml, or .yml specification.");
      return;
    }
    setFile(dropped);
    setError("");
  }

  async function ingestSpecification(id: string) {
    if (sourceMode === "file" && !file) {
      setError("Choose an OpenAPI JSON or YAML file first.");
      return;
    }
    if (sourceMode === "url" && !specUrl.trim()) {
      setError("Enter an HTTP or HTTPS URL pointing to an OpenAPI JSON or YAML specification.");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const response =
        sourceMode === "url"
          ? await fetch("/api/specs/from-url", {
              method: "POST",
              headers: { "content-type": "application/json" },
              body: JSON.stringify({ url: specUrl.trim() }),
            })
          : await fetch("/api/specs", {
              method: "POST",
              headers: { "x-file-name": file!.name, "content-type": file!.type || "application/octet-stream" },
              body: file!,
            });
      const payload = await response.json();
      if (!response.ok) {
        throw new Error(typeof payload.detail === "string" ? payload.detail : "The specification could not be processed.");
      }
      const { source_document: sourceSpecification, source_url: fetchedUrl, ...catalogueData } = payload;
      const specLabel =
        sourceMode === "url"
          ? (
              (typeof catalogueData.filename === "string" && catalogueData.filename) ||
              (typeof catalogueData.source_filename === "string" && catalogueData.source_filename) ||
              (() => {
                try {
                  const tail = new URL(typeof fetchedUrl === "string" ? fetchedUrl : specUrl.trim()).pathname.split("/").pop();
                  return tail && /\.(json|yaml|yml)$/i.test(tail) ? tail : "openapi.json";
                } catch {
                  return "openapi.json";
                }
              })()
            )
          : file!.name;
      const now = new Date().toISOString();
      const existing = await getProject(id);
      const availableOperationIds = new Set((catalogueData.operations ?? []).map((operation: Operation) => operation.id));
      const retainedSelection = existing?.generationVersions.length
        ? (existing.selectedOperationIds ?? []).filter((operationId) => availableOperationIds.has(operationId))
        : (catalogueData.operations ?? []).filter((operation: Operation) => operation.method === "GET").map((operation: Operation) => operation.id);
      const project: StoredProject = {
        id,
        name: projectName.trim() || specLabel.replace(/\.[^.]+$/, ""),
        requirement: requirement || existing?.requirement || "",
        createdAt: existing?.createdAt ?? now,
        updatedAt: now,
        stage: "catalogued",
        filename: specLabel,
        sourceUrl: sourceMode === "url" ? (typeof fetchedUrl === "string" ? fetchedUrl : specUrl.trim()) : null,
        catalogue: catalogueData,
        sourceSpecification,
        selectedOperationIds: retainedSelection,
        generationOptions: existing?.generationOptions,
        generationVersions: existing?.generationVersions ?? [],
        generationError: null,
        validationRecords: existing?.validationRecords ?? [],
        processingStatus: existing?.processingStatus ?? "idle",
      };
      await saveProject(project);
      setProjectId(id);
      setCatalogue(catalogueData as Catalogue);
      setHasSourceSpec(Boolean(sourceSpecification));
      setSelected(new Set(retainedSelection));
      selectedRef.current = new Set(retainedSelection);
      if (!existing?.generationVersions.length) {
        try {
          const result = await generateAndStoreVersion(id);
          setGenerationVersions(result.project.generationVersions);
          router.replace(`/projects/${id}`);
        } catch (generationError) {
          const message = generationError instanceof Error ? generationError.message : "Initial package generation failed. Retry from the project overview.";
          await updateProject(id, { stage: "failed", processingStatus: "failed", generationError: message });
          router.replace(`/projects/${id}`);
        }
      } else {
        setStage("catalogue");
        router.replace(`/projects/${id}/configure`);
      }
    } catch (uploadError) {
      setError(uploadError instanceof Error ? uploadError.message : "Could not load specification. Check the input and try again.");
    } finally {
      setLoading(false);
    }
  }

  async function handleUpload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const id = projectId ?? crypto.randomUUID();
    if (!projectId && projectName.trim()) {
      const now = new Date().toISOString();
      await saveProject({
        id, name: projectName.trim(), requirement, createdAt: now, updatedAt: now, stage: "draft",
        filename: null, sourceUrl: null, catalogue: null, sourceSpecification: null, selectedOperationIds: [], generationVersions: [], validationRecords: [], processingStatus: "idle",
      });
      setProjectId(id);
    }
    await ingestSpecification(id);
  }

  function persistSelection(next: Set<string>) {
    selectedRef.current = next;
    setSelected(next);
    if (projectId) {
      setPendingSelectionWrites((count) => count + 1);
      selectionWriteQueue.current = selectionWriteQueue.current.then(async () => {
        const updated = await updateProject(projectId, { selectedOperationIds: [...next] });
        if (!updated) throw new Error("Selection could not be saved locally.");
      }).catch((saveError) => {
        setError(saveError instanceof Error ? saveError.message : "Selection could not be saved locally.");
      }).finally(() => setPendingSelectionWrites((count) => Math.max(0, count - 1)));
    }
  }

  function toggleOperation(id: string) {
    const next = new Set(selectedRef.current);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    persistSelection(next);
  }

  function updateGenerationOptions(next: GenerationOptions) {
    setGenerationOptions(next);
    if (projectId) {
      setPendingSelectionWrites((count) => count + 1);
      selectionWriteQueue.current = selectionWriteQueue.current.then(async () => {
        const updated = await updateProject(projectId, { generationOptions: next });
        if (!updated) throw new Error("Configuration settings could not be saved locally.");
      }).catch((saveError) => {
        setError(saveError instanceof Error ? saveError.message : "Configuration settings could not be saved locally.");
      }).finally(() => setPendingSelectionWrites((count) => Math.max(0, count - 1)));
    }
  }

  const handleOptionsValidityChange = useCallback((valid: boolean) => {
    setOptionsValid(valid);
  }, []);

  const selectedGetCount = catalogue?.operations.filter((operation) => operation.method === "GET" && selected.has(operation.id)).length ?? 0;

  async function downloadLatestPackage() {
    if (!generationVersions.length) return;
    setDownloadBusy(true);
    setError("");
    try {
      const latest = generationVersions[generationVersions.length - 1];
      await downloadGenerationZip(projectName || "integration", latest, generationVersions.length);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "ZIP download failed. Try again.");
    } finally {
      setDownloadBusy(false);
    }
  }

  async function generateSelectedPackage() {
    if (!projectId || !catalogue || selectedGetCount === 0 || !optionsValid || pendingSelectionWrites > 0) return;
    setGenerationBusy(true);
    setError("");
    try {
      await selectionWriteQueue.current;
      const result = await generateAndStoreVersion(projectId);
      setGenerationVersions(result.project.generationVersions);
      router.push(`/projects/${projectId}/code`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Package generation failed. Try again.");
    } finally {
      setGenerationBusy(false);
    }
  }

  return (
    <div className="page-shell">
      {loadingProject && <div className="loading-card" role="status">Loading project from this browser…</div>}

      {!loadingProject && <>
      <section className="hero">
        <div className="eyebrow"><span className="eyebrow-line" /> API INTEGRATION WORKSPACE</div>
        <h1>{stage === "catalogue" ? projectName : "Create Project"}</h1>
        <p className="hero-copy">{stage === "catalogue" ? "Review the documented API and choose which operations to include in your integration." : "Upload API documentation, describe your integration, and choose the operations to include."}</p>
      </section>

      {stage === "project" && (
        <div className="v6-create-page">
          <section className="v6-create-header">
            <div className="v6-create-header-copy">
              <h1>Create Project</h1>
              <p>
                Provide an OpenAPI or Swagger specification and generate a deterministic Python starter package. Analysis runs locally in this browser.
              </p>
            </div>
            <Link className="secondary-button back-projects-button" href="/projects">
              <span className="material-symbols" aria-hidden="true">arrow_back</span>
              Back to Projects
            </Link>
          </section>

          <form className="v6-create-form" onSubmit={handleProjectSubmit}>
            {/* SECTION 1: API DOCUMENTATION */}
            <section className="v6-create-card" aria-labelledby="doc-source-heading">
              <div className="v6-create-card-head">
                <h2 id="doc-source-heading">API Documentation</h2>
                <p>Choose how you want to provide the API reference. No API keys or credentials are required.</p>
              </div>

              <div role="radiogroup" aria-label="Documentation input method" className="v6-source-grid">
                <button
                  type="button"
                  role="radio"
                  aria-checked={sourceMode === "url"}
                  className={`v6-source-option${sourceMode === "url" ? " is-active" : ""}`}
                  onClick={() => {
                    setSourceMode("url");
                    setError("");
                  }}
                >
                  <span className="material-symbols" aria-hidden="true">link</span>
                  <span>
                    <b>Documentation URL</b>
                    <small>Direct JSON/YAML URL</small>
                  </span>
                </button>
                <button
                  type="button"
                  role="radio"
                  aria-checked={sourceMode === "file"}
                  className={`v6-source-option${sourceMode === "file" ? " is-active" : ""}`}
                  onClick={() => {
                    setSourceMode("file");
                    setError("");
                  }}
                >
                  <span className="material-symbols" aria-hidden="true">upload_file</span>
                  <span>
                    <b>OpenAPI / Swagger file</b>
                    <small>JSON or YAML</small>
                  </span>
                </button>
                <button
                  type="button"
                  role="radio"
                  aria-checked="false"
                  disabled
                  className="v6-source-option is-disabled"
                  title="Combined URL and file ingestion is coming later"
                >
                  <span className="material-symbols" aria-hidden="true">library_add</span>
                  <span>
                    <b>Both</b>
                    <small>Coming later</small>
                  </span>
                </button>
              </div>

              {sourceMode === "url" ? (
                <div className="v6-field-group">
                  <label htmlFor="openapi-url">Direct OpenAPI / Swagger URL (JSON or YAML)</label>
                  <input
                    id="openapi-url"
                    name="openapi-url"
                    type="url"
                    placeholder="https://petstore3.swagger.io/api/v3/openapi.json"
                    value={specUrl}
                    onChange={(event) => {
                      setSpecUrl(event.target.value);
                      setError("");
                    }}
                    autoComplete="off"
                  />
                  <small className="v6-url-boundary">
                    Only this single specification document is fetched (HTTP/HTTPS, max 2 MB, 10s timeout). Local/private networks and ordinary HTML webpages are blocked. No discovered API endpoints are ever called.
                  </small>
                </div>
              ) : (
                <div className="v6-field-group">
                  <label htmlFor="openapi-file">OpenAPI / Swagger file (JSON or YAML)</label>
                  <div
                    className={`v6-dropzone${dragActive ? " is-drag-active" : ""}${file ? " has-file" : ""}`}
                    onDragOver={(event) => {
                      event.preventDefault();
                      setDragActive(true);
                    }}
                    onDragLeave={() => setDragActive(false)}
                    onDrop={handleDrop}
                  >
                    <div className="v6-dropzone-info">
                      <span className="material-symbols" aria-hidden="true">description</span>
                      <div>
                        {file ? (
                          <>
                            <b>{file.name}</b>
                            <small>{(file.size / 1024).toFixed(1)} KB · Ready to validate and generate</small>
                          </>
                        ) : (
                          <>
                            <span>Drop your <code>openapi.json</code> or <code>swagger.yaml</code> file here, or browse</span>
                            <small>Accepted formats: .json, .yaml, .yml · Maximum size: 2 MB</small>
                          </>
                        )}
                      </div>
                    </div>
                    <div className="v6-dropzone-actions">
                      <input
                        id="openapi-file"
                        name="file"
                        type="file"
                        className="sr-only"
                        accept=".json,.yaml,.yml,application/json,application/yaml,text/yaml"
                        onChange={handleFileChange}
                      />
                      {file && (
                        <button
                          type="button"
                          className="v6-dropzone-clear"
                          onClick={() => {
                            setFile(null);
                            setError("");
                          }}
                        >
                          Remove
                        </button>
                      )}
                      <label htmlFor="openapi-file" className="v6-choose-file-btn">
                        {file ? "Change File" : "Choose File"}
                      </label>
                    </div>
                  </div>
                </div>
              )}
            </section>

            {/* SECTION 2: WHAT DO YOU WANT TO GENERATE? */}
            <section className="v6-create-card" aria-labelledby="gen-req-heading">
              <div className="v6-create-card-head-row">
                <div className="v6-create-card-head">
                  <h2 id="gen-req-heading">What do you want to generate?</h2>
                  <p>
                    Start with the default deterministic Python starter package. Individual capability toggles below reflect what this MVP currently includes.
                  </p>
                </div>
                <span className="v6-mode-badge">Starter package</span>
              </div>

              <div className="v6-cap-grid">
                <label className="v6-cap-starter">
                  <input type="checkbox" checked disabled />
                  <div>
                    <div className="v6-cap-starter-title">
                      <b>Complete API starter package</b>
                      <span className="v6-default-pill">Default</span>
                    </div>
                    <small>
                      Automatically includes API client, authentication scaffolding, basic error handling, basic request logging, <code>.env.example</code>, and <code>README.md</code> for selected GET operations.
                    </small>
                  </div>
                </label>

                <label className="v6-cap-item is-required">
                  <input type="checkbox" checked disabled />
                  <span>API client</span>
                  <small>Required</small>
                </label>

                <label className="v6-cap-item is-required">
                  <input type="checkbox" checked disabled />
                  <span>Authentication setup</span>
                  <small>Required</small>
                </label>

                <label className="v6-cap-item is-required">
                  <input type="checkbox" checked disabled />
                  <span>Error handling</span>
                  <small>Required</small>
                </label>

                <label className="v6-cap-item is-planned" title="Generic pagination helper is emitted only when explicit x-pagination is documented">
                  <input type="checkbox" checked={false} disabled />
                  <span>Pagination</span>
                  <small>Explicit only</small>
                </label>
              </div>

              <div className="v6-field-group v6-req-group">
                <label htmlFor="project-requirement">
                  Custom requirement <span className="v6-opt-label">(optional)</span>
                </label>
                <textarea
                  id="project-requirement"
                  rows={3}
                  value={requirement}
                  onChange={(event) => setRequirement(event.target.value)}
                  placeholder="For example, retrieve scheduled events and invitee details for a specified date range for weekly reporting."
                />
              </div>
            </section>

            {/* SECTION 3: PROJECT DETAILS */}
            <section className="v6-create-card v6-details-card" aria-label="Project details">
              <div className="v6-field-group">
                <label htmlFor="project-name">Project Name</label>
                <input
                  id="project-name"
                  name="project-name"
                  type="text"
                  required
                  placeholder="e.g. Calendly Data Sync"
                  value={projectName}
                  onChange={(event) => setProjectName(event.target.value)}
                  autoComplete="off"
                />
                <small>Used as the workspace title and downloaded ZIP archive name.</small>
              </div>

              <div className="v6-field-group">
                <label htmlFor="project-language">Programming Language</label>
                <select id="project-language" value="python" disabled aria-readonly="true">
                  <option value="python">Python</option>
                  <option value="typescript" disabled>TypeScript (Coming later)</option>
                  <option value="go" disabled>Go (Coming later)</option>
                </select>
                <small>Python output only in this MVP.</small>
              </div>
            </section>

            {error && <div className="error-message v6-create-error" role="alert">{error}</div>}

            <div className="v6-create-footer">
              <span>Project data is stored locally in this browser. No live provider calls are made.</span>
              <button
                className="primary-button v6-create-submit"
                type="submit"
                disabled={!projectName.trim() || (sourceMode === "file" ? !file : !specUrl.trim()) || loading}
              >
                <span className="material-symbols" aria-hidden="true">auto_awesome</span>
                {loading ? (sourceMode === "url" ? "Fetching and generating…" : "Validating and generating…") : "Create Project & Generate"}
              </button>
            </div>
          </form>
        </div>
      )}

      {stage === "upload" && <section className="project-card" aria-labelledby="upload-heading">
        <div className="card-heading-row">
          <div>
            <div className="step-label"><span>02</span> &nbsp; API DOCUMENTATION</div>
            <h2 id="upload-heading">{initialProjectId ? "Replace OpenAPI specification" : "Add your OpenAPI spec"}</h2>
            <p className="card-subtitle">Upload a JSON or YAML file. We validate and catalogue documented operations.</p>
          </div>
          <div className="card-icon" aria-hidden="true">⇧</div>
        </div>
        <div className="source-choice-row" aria-label="Documentation source">
          <button
            type="button"
            className={`source-choice${sourceMode === "url" ? " active" : ""}`}
            onClick={() => {
              setSourceMode("url");
              setError("");
            }}
          >
            <span className="material-symbols">link</span>
            <span><b>Documentation URL</b><small>Direct JSON/YAML URL</small></span>
          </button>
          <button
            type="button"
            className={`source-choice${sourceMode === "file" ? " active" : ""}`}
            onClick={() => {
              setSourceMode("file");
              setError("");
            }}
          >
            <span className="material-symbols">upload_file</span>
            <span><b>OpenAPI / Swagger file</b><small>JSON or YAML · available now</small></span>
          </button>
          <div className="source-choice unavailable" aria-disabled="true" title="Combined source ingestion is deferred"><span className="material-symbols">library_add</span><span><b>Both</b><small>Coming later</small></span></div>
        </div>
        <form className="project-form upload-form" onSubmit={handleUpload}>
          {sourceMode === "url" ? (
            <>
              <label htmlFor="replace-openapi-url">DIRECT OPENAPI / SWAGGER URL</label>
              <input
                id="replace-openapi-url"
                name="openapi-url"
                type="url"
                placeholder="https://petstore3.swagger.io/api/v3/openapi.json"
                value={specUrl}
                onChange={(event) => {
                  setSpecUrl(event.target.value);
                  setError("");
                }}
                autoComplete="off"
              />
              <span className="file-help">Only this specification document is fetched (HTTP/HTTPS, max 2 MB, 10s timeout). Private/local IPs and HTML webpages are blocked.</span>
            </>
          ) : (
            <>
              <label htmlFor="openapi-file">OPENAPI / SWAGGER FILE</label>
              <div className="file-picker-wrap">
                <input id="openapi-file" name="file" type="file" accept=".json,.yaml,.yml,application/json,application/yaml,text/yaml" onChange={handleFileChange} />
                <span className="file-help">Accepted formats: .json, .yaml, .yml · Maximum size: 2 MB</span>
              </div>
              {file && <div className="selected-file"><span className="footer-icon">◈</span>{file.name}<span>{(file.size / 1024).toFixed(1)} KB</span></div>}
            </>
          )}
          {error && <div className="error-message" role="alert">{error}</div>}
          <div className="upload-actions">
            <button className="secondary-button" type="button" onClick={() => { setStage(initialProjectId && catalogue ? "catalogue" : "project"); setError(""); }}>Back</button>
            <button className="primary-button" type="submit" disabled={loading || (sourceMode === "file" ? !file : !specUrl.trim())}>
              {loading ? (sourceMode === "url" ? "Fetching specification…" : "Validating specification…") : initialProjectId ? "Validate and replace specification" : "Validate and discover operations"} <span aria-hidden="true">→</span>
            </button>
          </div>
        </form>
      </section>}

      {stage === "catalogue" && catalogue && (
        <ConfigureWorkspace
          projectId={initialProjectId}
          projectName={projectName}
          catalogue={catalogue}
          selected={selected}
          generationOptions={generationOptions}
          generationVersions={generationVersions}
          needsSourceRefresh={Boolean(initialProjectId && !hasSourceSpec)}
          generationBusy={generationBusy}
          downloadBusy={downloadBusy}
          pendingSelectionWrites={pendingSelectionWrites}
          onToggleOperation={toggleOperation}
          onSetSelection={persistSelection}
          onUpdateOptions={updateGenerationOptions}
          onOptionsValidityChange={handleOptionsValidityChange}
          onDownloadLatest={downloadLatestPackage}
          onRegenerate={generateSelectedPackage}
          onConfirmReplaceSpec={() => {
            setFile(null);
            setStage("upload");
            setError("");
          }}
        />
      )}

      {error && stage === "catalogue" && <div className="error-message standalone-error" role="alert">{error}</div>}

      </>}
      <footer className="page-footer"><span>LOCAL PROJECT WORKSPACE</span><span>DOCUMENTED API DATA ONLY</span></footer>
    </div>
  );
}
