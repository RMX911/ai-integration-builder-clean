import {
  appendGenerationVersion,
  getProject,
  updateProject,
  type GenerationVersion,
  type ResolvedFixRecord,
  type StoredProject,
  type ValidationCheck,
  type ValidationIssue,
  type ValidationRecord,
} from "@/lib/project-store";

type ValidationApiResponse = {
  status: "passed" | "warning" | "failed";
  summary: {
    passed: number;
    warning: number;
    failed: number;
    not_run: number;
  };
  checks: ValidationCheck[];
  issues: ValidationIssue[];
};

type ApplyFixApiResponse = {
  files: Record<string, string>;
  applied_fix: {
    id: string;
    title: string;
    file: string;
    line_start?: number | null;
    before: string;
    after: string;
  };
  validation: ValidationApiResponse;
};

export function latestValidationForVersion(
  project: StoredProject | null | undefined,
  versionId?: string | null,
): ValidationRecord | null {
  if (!project?.validationRecords?.length || !versionId) return null;
  for (let i = project.validationRecords.length - 1; i >= 0; i--) {
    if (project.validationRecords[i].versionId === versionId) {
      return project.validationRecords[i];
    }
  }
  return null;
}

export async function runAndStoreValidation(
  projectId: string,
  versionId: string,
): Promise<{ project: StoredProject; record: ValidationRecord }> {
  const source = await getProject(projectId);
  if (!source) throw new Error("This project is no longer available in this browser.");
  const version = source.generationVersions.find((item) => item.id === versionId);
  if (!version) throw new Error("The selected generation version could not be found.");

  const response = await fetch("/api/validation", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ files: version.files }),
  });
  const payload = (await response.json()) as ValidationApiResponse & { detail?: string };
  if (!response.ok) {
    throw new Error(payload.detail || "Static validation failed.");
  }

  const previousForVersion = latestValidationForVersion(source, versionId);
  const record: ValidationRecord = {
    id: crypto.randomUUID(),
    createdAt: new Date().toISOString(),
    versionId,
    status: payload.status,
    summary: payload.summary,
    checks: payload.checks,
    issues: payload.issues as unknown as Array<Record<string, unknown>>,
    resolvedFixes: previousForVersion?.resolvedFixes ?? [],
  };

  const nextRecords = [...(source.validationRecords ?? []), record];
  const updated = await updateProject(projectId, { validationRecords: nextRecords });
  if (!updated) throw new Error("Validation completed, but results could not be saved locally.");
  return { project: updated, record };
}

export async function applyProposedFixAndRevalidate(
  projectId: string,
  versionId: string,
  fixId: string,
  file: string,
): Promise<{ project: StoredProject; version: GenerationVersion; record: ValidationRecord }> {
  const source = await getProject(projectId);
  if (!source) throw new Error("This project is no longer available in this browser.");
  const baseVersion = source.generationVersions.find((item) => item.id === versionId);
  if (!baseVersion) throw new Error("The selected generation version could not be found.");

  const response = await fetch("/api/validation/apply-fix", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      files: baseVersion.files,
      fix_id: fixId,
      file,
    }),
  });
  const payload = (await response.json()) as ApplyFixApiResponse & { detail?: string };
  if (!response.ok) {
    throw new Error(payload.detail || "Applying the proposed fix failed.");
  }

  const newVersionId = crypto.randomUUID();
  const newVersion: GenerationVersion = {
    id: newVersionId,
    createdAt: new Date().toISOString(),
    files: payload.files,
    operationIds: baseVersion.operationIds,
    documentedOperationIds: baseVersion.documentedOperationIds,
    sourceReferences: baseVersion.sourceReferences,
    sourceFilename: baseVersion.sourceFilename,
    sourceDigest: baseVersion.sourceDigest,
    warnings: baseVersion.warnings,
    options: baseVersion.options,
    requirement: baseVersion.requirement,
    requirementAnalysis: baseVersion.requirementAnalysis,
    appliedFix: {
      fixId: payload.applied_fix.id,
      title: payload.applied_fix.title,
      file: payload.applied_fix.file,
      fromVersionId: baseVersion.id,
    },
  };

  const withVersion = await appendGenerationVersion(projectId, newVersion);
  if (!withVersion) throw new Error("The fix was applied, but the new version could not be saved locally.");

  const previousForBase = latestValidationForVersion(withVersion, baseVersion.id);
  const resolvedEntry: ResolvedFixRecord = {
    fixId: payload.applied_fix.id,
    title: payload.applied_fix.title,
    file: payload.applied_fix.file,
    lineStart: payload.applied_fix.line_start,
    before: payload.applied_fix.before,
    after: payload.applied_fix.after,
    appliedAt: new Date().toISOString(),
    fromVersionId: baseVersion.id,
    resultVersionId: newVersionId,
  };

  const record: ValidationRecord = {
    id: crypto.randomUUID(),
    createdAt: new Date().toISOString(),
    versionId: newVersionId,
    status: payload.validation.status,
    summary: payload.validation.summary,
    checks: payload.validation.checks,
    issues: payload.validation.issues as unknown as Array<Record<string, unknown>>,
    resolvedFixes: [...(previousForBase?.resolvedFixes ?? []), resolvedEntry],
  };

  const nextRecords = [...(withVersion.validationRecords ?? []), record];
  const updated = await updateProject(projectId, { validationRecords: nextRecords });
  if (!updated) throw new Error("Revalidation completed, but results could not be saved locally.");
  return { project: updated, version: newVersion, record };
}
