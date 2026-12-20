import {
  getProject,
  normalizeGenerationOptions,
  updateProject,
  type MockTestIssue,
  type MockTestRunRecord,
  type MockTestScenario,
  type MockTestStep,
  type StoredProject,
} from "@/lib/project-store";

type MockTestApiResponse = {
  is_simulated: boolean;
  executed_python: boolean;
  live_network_call: boolean;
  operation_id: string;
  method: string;
  path: string;
  scenario: MockTestScenario;
  status: "passed" | "warning" | "failed";
  status_code: number;
  status_text: string;
  duration_ms: number;
  summary: string;
  request: MockTestRunRecord["request"];
  response: MockTestRunRecord["response"];
  issues: MockTestIssue[];
  steps: MockTestStep[];
};

const MAX_STORED_RUNS_PER_PROJECT = 50;

export function mockTestsForVersion(
  project: StoredProject | null,
  versionId?: string | null,
): MockTestRunRecord[] {
  if (!project || !versionId) return [];
  const runs = project.mockTestRuns ?? [];
  return runs
    .filter((run) => run.versionId === versionId)
    .sort((a, b) => b.createdAt.localeCompare(a.createdAt));
}

export async function runAndStoreMockTest(input: {
  projectId: string;
  versionId: string;
  operationId: string;
  method: string;
  path: string;
  scenario: MockTestScenario;
  params: Record<string, string>;
  customJson?: string;
}): Promise<{ project: StoredProject; record: MockTestRunRecord }> {
  const project = await getProject(input.projectId);
  if (!project) throw new Error("Project is not stored in this browser.");
  if (!project.sourceSpecification) {
    throw new Error("The uploaded OpenAPI specification is unavailable for this project. Replace the specification in Configure first.");
  }

  const versionIndex = project.generationVersions.findIndex((v) => v.id === input.versionId);
  if (versionIndex < 0) {
    throw new Error("The selected generated version could not be found.");
  }
  const version = project.generationVersions[versionIndex];
  const options = normalizeGenerationOptions(version.options ?? project.generationOptions);

  const response = await fetch("/api/mock-tests/run", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      source_specification: project.sourceSpecification,
      operation_id: input.operationId,
      method: input.method,
      path: input.path,
      scenario: input.scenario,
      params: input.params,
      custom_json: input.customJson,
      package_name: options.packageName,
    }),
  });

  const payload = (await response.json()) as MockTestApiResponse & { detail?: string };
  if (!response.ok) {
    throw new Error(payload?.detail ?? "Mock fixture check failed.");
  }

  const record: MockTestRunRecord = {
    id: crypto.randomUUID(),
    createdAt: new Date().toISOString(),
    versionId: version.id,
    versionNumber: versionIndex + 1,
    is_simulated: true,
    executed_python: false,
    live_network_call: false,
    operationId: payload.operation_id,
    method: payload.method,
    path: payload.path,
    scenario: payload.scenario,
    status: payload.status,
    statusCode: payload.status_code,
    statusText: payload.status_text,
    durationMs: payload.duration_ms,
    summary: payload.summary,
    request: payload.request,
    response: payload.response,
    issues: payload.issues ?? [],
    steps: payload.steps ?? [],
  };

  const existingRuns = project.mockTestRuns ?? [];
  const nextRuns = [record, ...existingRuns].slice(0, MAX_STORED_RUNS_PER_PROJECT);
  const updated = await updateProject(project.id, { mockTestRuns: nextRuns });
  if (!updated) throw new Error("Could not save mock test run locally.");

  return { project: updated, record };
}

export async function clearMockTestsForVersion(
  projectId: string,
  versionId: string,
): Promise<StoredProject> {
  const project = await getProject(projectId);
  if (!project) throw new Error("Project is not stored in this browser.");
  const remaining = (project.mockTestRuns ?? []).filter((run) => run.versionId !== versionId);
  const updated = await updateProject(projectId, { mockTestRuns: remaining });
  if (!updated) throw new Error("Could not clear mock test history locally.");
  return updated;
}
