import {
  appendGenerationVersion,
  getProject,
  normalizeGenerationOptions,
  updateProject,
  type GenerationVersion,
  type RequirementAnalysis,
  type StoredProject,
} from "@/lib/project-store";

type GeneratedPayload = {
  files: Record<string, string>;
  operation_ids: string[];
  documented_operation_ids: Array<string | null>;
  source_references: string[];
  source_digest: string;
  warnings: string[];
  options?: {
    include_readme: boolean;
    include_env_example: boolean;
    package_name: string;
    timeout_seconds: number;
  };
  requirement_analysis?: RequirementAnalysis | null;
};

type CatalogueOperation = { id: string; method: string };
type Catalogue = { operations?: CatalogueOperation[] };

export async function generateAndStoreVersion(projectId: string): Promise<{ project: StoredProject; version: GenerationVersion }> {
  const source = await getProject(projectId);
  if (!source) throw new Error("This project is no longer available in this browser.");
  if (!source.sourceSpecification) throw new Error("This project predates source-specification storage. Re-upload the OpenAPI file in Configure before generating.");

  const catalogue = source.catalogue as Catalogue | null;
  const eligible = new Set((catalogue?.operations ?? []).filter((operation) => operation.method === "GET").map((operation) => operation.id));
  const selectedEligible = source.selectedOperationIds.filter((id) => eligible.has(id));
  if (!selectedEligible.length) throw new Error("Select at least one read-only GET operation in Configure before generating.");

  const options = normalizeGenerationOptions(source.generationOptions);
  await updateProject(projectId, { processingStatus: "processing", generationError: null });
  let response: Response;
  try {
    response = await fetch("/api/generation", {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({
        document: source.sourceSpecification,
        selected_operation_ids: source.selectedOperationIds,
        filename: source.filename ?? "openapi.yaml",
        project_name: source.name,
        include_readme: options.includeReadme,
        include_env_example: options.includeEnvExample,
        package_name: options.packageName,
        timeout_seconds: options.timeoutSeconds,
        requirement: source.requirement ?? "",
        source_url: source.sourceUrl ?? null,
      }),
    });
  } catch (cause) {
    const message = cause instanceof Error ? cause.message : "The generation service could not be reached.";
    await updateProject(projectId, { processingStatus: "failed", generationError: message, stage: source.generationVersions.length ? "generated" : "failed" });
    throw new Error(message);
  }
  const payload = await response.json() as GeneratedPayload & { detail?: string };
  if (!response.ok) {
    const message = payload.detail || "Package generation failed.";
    await updateProject(projectId, { processingStatus: "failed", generationError: message, stage: source.generationVersions.length ? "generated" : "failed" });
    throw new Error(message);
  }

  const version: GenerationVersion = {
    id: crypto.randomUUID(),
    createdAt: new Date().toISOString(),
    files: payload.files,
    operationIds: payload.operation_ids,
    documentedOperationIds: payload.documented_operation_ids,
    sourceReferences: payload.source_references,
    sourceFilename: source.filename ?? undefined,
    sourceDigest: payload.source_digest,
    warnings: payload.warnings,
    options: payload.options
      ? {
          includeReadme: payload.options.include_readme,
          includeEnvExample: payload.options.include_env_example,
          packageName: payload.options.package_name,
          timeoutSeconds: payload.options.timeout_seconds,
        }
      : options,
    requirement: (source.requirement ?? "").trim(),
    requirementAnalysis: payload.requirement_analysis ?? null,
  };
  const project = await appendGenerationVersion(source.id, version);
  if (!project) throw new Error("The package was generated but the local project could not be updated.");
  return { project, version };
}

export async function downloadGenerationZip(projectName: string, version: GenerationVersion, versionNumber: number): Promise<void> {
  const response = await fetch("/api/generation/archive", {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ files: version.files, archive_name: projectName || "integration" }),
  });
  if (!response.ok) {
    const payload = await response.json();
    throw new Error(payload.detail || "ZIP download failed.");
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${(projectName || "integration").replace(/[^A-Za-z0-9_-]+/g, "-")}-v${versionNumber}.zip`;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
