export type ProjectStage = "draft" | "catalogued" | "generated" | "validated" | "failed";

export type GenerationOptions = {
  includeReadme: boolean;
  includeEnvExample: boolean;
  packageName: string;
  timeoutSeconds: number;
};

export const DEFAULT_GENERATION_OPTIONS: GenerationOptions = {
  includeReadme: true,
  includeEnvExample: true,
  packageName: "integration",
  timeoutSeconds: 30,
};

export function normalizeGenerationOptions(options?: Partial<GenerationOptions> | null): GenerationOptions {
  const timeout = typeof options?.timeoutSeconds === "number" && Number.isFinite(options.timeoutSeconds)
    ? Math.round(options.timeoutSeconds)
    : DEFAULT_GENERATION_OPTIONS.timeoutSeconds;
  return {
    includeReadme: options?.includeReadme ?? DEFAULT_GENERATION_OPTIONS.includeReadme,
    includeEnvExample: options?.includeEnvExample ?? DEFAULT_GENERATION_OPTIONS.includeEnvExample,
    packageName: typeof options?.packageName === "string" && options.packageName.trim()
      ? options.packageName.trim()
      : DEFAULT_GENERATION_OPTIONS.packageName,
    timeoutSeconds: Math.min(120, Math.max(5, timeout)),
  };
}

export type ProposedFix = {
  id: string;
  title: string;
  file: string;
  line_start?: number | null;
  before: string;
  after: string;
};

export type ValidationIssue = {
  id: string;
  check_id: string;
  rule: string;
  severity: "error" | "warning";
  file: string | null;
  line: number | null;
  message: string;
  why_it_matters?: string;
  proposed_fix?: ProposedFix | null;
};

export type ValidationCheck = {
  id: string;
  category: string;
  name: string;
  status: "passed" | "warning" | "failed" | "not_run";
  summary: string;
  issues: ValidationIssue[];
};

export type ResolvedFixRecord = {
  fixId: string;
  title: string;
  file: string;
  lineStart?: number | null;
  before: string;
  after: string;
  appliedAt: string;
  fromVersionId: string;
  resultVersionId: string;
};

export type RequirementAnalysis = {
  original_text: string;
  status: "fulfilled" | "partial" | "unfulfilled";
  matched_selected_operations: Array<{
    source_reference: string;
    method: string;
    path: string;
    operation_id?: string | null;
    summary?: string | null;
    function_name?: string;
    module?: string;
    matched_terms?: string[];
  }>;
  matched_unselected_operations: Array<{
    source_reference: string;
    method: string;
    path: string;
    operation_id?: string | null;
    summary?: string | null;
  }>;
  matched_non_get_operations: Array<{
    source_reference: string;
    method: string;
    path: string;
    operation_id?: string | null;
    summary?: string | null;
  }>;
  matched_parameters: Array<{
    operation: string;
    name: string;
    in: string;
    required: string;
  }>;
  unfulfilled_notes: string[];
  helper_module: string | null;
  interpreter?: "gemini" | "deterministic" | "deterministic_fallback";
  interpreter_model?: string | null;
  fallback_reason?: string | null;
  confidence?: "high" | "medium" | "low" | null;
  requested_capabilities?: string[];
  filters?: Array<{
    operation: string;
    name: string;
    in: string;
    reason?: string;
  }>;
  missing_information?: string[];
  rejected_invalid_operations?: string[];
  rejected_invalid_parameters?: string[];
};

export type GenerationVersion = {
  id: string;
  createdAt: string;
  files: Record<string, string>;
  operationIds?: string[];
  documentedOperationIds?: Array<string | null>;
  sourceReferences?: string[];
  sourceFilename?: string;
  sourceDigest?: string;
  warnings?: string[];
  options?: GenerationOptions;
  requirement?: string;
  requirementAnalysis?: RequirementAnalysis | null;
  appliedFix?: {
    fixId: string;
    title: string;
    file: string;
    fromVersionId: string;
  };
};

export type ValidationRecord = {
  id: string;
  createdAt: string;
  status: "passed" | "warning" | "failed";
  issues: Array<Record<string, unknown>>;
  versionId?: string;
  summary?: {
    passed: number;
    warning: number;
    failed: number;
    not_run: number;
  };
  checks?: ValidationCheck[];
  resolvedFixes?: ResolvedFixRecord[];
};

export type MockTestScenario =
  | "schema_200"
  | "custom_json"
  | "error_401"
  | "error_404"
  | "error_500";

export type MockTestIssue = {
  severity: "error" | "warning";
  code: string;
  path: string;
  message: string;
};

export type MockTestStep = {
  name: string;
  status: "passed" | "warning" | "failed" | "skipped";
  detail: string;
};

export type MockTestRunRecord = {
  id: string;
  createdAt: string;
  versionId: string;
  versionNumber: number;
  is_simulated: true;
  executed_python: false;
  live_network_call: false;
  operationId: string;
  method: string;
  path: string;
  scenario: MockTestScenario;
  status: "passed" | "warning" | "failed";
  statusCode: number;
  statusText: string;
  durationMs: number;
  summary: string;
  request: {
    method: string;
    url: string;
    documented_server: string;
    path: string;
    query: Record<string, string>;
    headers: Record<string, string>;
    package_hint: string;
  };
  response: {
    status_code: number;
    status_text: string;
    headers: Record<string, string>;
    body: unknown;
  };
  issues: MockTestIssue[];
  steps: MockTestStep[];
};

export type StoredProject = {
  id: string;
  name: string;
  requirement: string;
  createdAt: string;
  updatedAt: string;
  stage: ProjectStage;
  filename: string | null;
  sourceUrl?: string | null;
  catalogue: unknown | null;
  sourceSpecification?: Record<string, unknown> | null;
  selectedOperationIds: string[];
  generationOptions?: GenerationOptions;
  generationVersions: GenerationVersion[];
  generationError?: string | null;
  validationRecords: ValidationRecord[];
  mockTestRuns?: MockTestRunRecord[];
  processingStatus: "idle" | "processing" | "complete" | "failed";
};

const DATABASE_NAME = "integration-builder";
const DATABASE_VERSION = 1;
const PROJECTS_STORE = "projects";

function openDatabase(): Promise<IDBDatabase> {
  if (typeof indexedDB === "undefined") {
    return Promise.reject(new Error("This browser does not support local project storage."));
  }

  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE_NAME, DATABASE_VERSION);
    request.onupgradeneeded = () => {
      const database = request.result;
      if (!database.objectStoreNames.contains(PROJECTS_STORE)) {
        database.createObjectStore(PROJECTS_STORE, { keyPath: "id" });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error("Could not open local project storage."));
  });
}

export async function listProjects(): Promise<StoredProject[]> {
  const database = await openDatabase();
  return new Promise((resolve, reject) => {
    const transaction = database.transaction(PROJECTS_STORE, "readonly");
    const request = transaction.objectStore(PROJECTS_STORE).getAll() as IDBRequest<StoredProject[]>;
    request.onsuccess = () => resolve(request.result.sort((a, b) => b.updatedAt.localeCompare(a.updatedAt)));
    request.onerror = () => reject(request.error ?? new Error("Could not read local projects."));
    transaction.oncomplete = () => database.close();
    transaction.onerror = () => reject(transaction.error ?? new Error("Could not read local projects."));
  });
}

export async function getProject(id: string): Promise<StoredProject | null> {
  const database = await openDatabase();
  return new Promise((resolve, reject) => {
    const transaction = database.transaction(PROJECTS_STORE, "readonly");
    const request = transaction.objectStore(PROJECTS_STORE).get(id) as IDBRequest<StoredProject | undefined>;
    request.onsuccess = () => resolve(request.result ?? null);
    request.onerror = () => reject(request.error ?? new Error("Could not load this project."));
    transaction.oncomplete = () => database.close();
    transaction.onerror = () => reject(transaction.error ?? new Error("Could not load this project."));
  });
}

export async function saveProject(project: StoredProject): Promise<void> {
  const database = await openDatabase();
  return new Promise((resolve, reject) => {
    const transaction = database.transaction(PROJECTS_STORE, "readwrite");
    transaction.objectStore(PROJECTS_STORE).put(project);
    transaction.oncomplete = () => {
      database.close();
      resolve();
    };
    transaction.onerror = () => {
      database.close();
      reject(transaction.error ?? new Error("Could not save this project locally."));
    };
    transaction.onabort = () => {
      database.close();
      reject(transaction.error ?? new Error("Could not save this project locally."));
    };
  });
}

export async function updateProject(id: string, changes: Partial<StoredProject>): Promise<StoredProject | null> {
  const database = await openDatabase();
  return new Promise((resolve, reject) => {
    const transaction = database.transaction(PROJECTS_STORE, "readwrite");
    const store = transaction.objectStore(PROJECTS_STORE);
    const request = store.get(id) as IDBRequest<StoredProject | undefined>;
    let updated: StoredProject | null = null;
    request.onsuccess = () => {
      if (!request.result) return;
      updated = { ...request.result, ...changes, updatedAt: new Date().toISOString() };
      store.put(updated);
    };
    transaction.oncomplete = () => {
      database.close();
      resolve(updated);
    };
    transaction.onerror = () => {
      database.close();
      reject(transaction.error ?? new Error("Could not update this project locally."));
    };
    transaction.onabort = () => {
      database.close();
      reject(transaction.error ?? new Error("Could not update this project locally."));
    };
  });
}

export async function appendGenerationVersion(id: string, version: GenerationVersion): Promise<StoredProject | null> {
  const database = await openDatabase();
  return new Promise((resolve, reject) => {
    const transaction = database.transaction(PROJECTS_STORE, "readwrite");
    const store = transaction.objectStore(PROJECTS_STORE);
    const request = store.get(id) as IDBRequest<StoredProject | undefined>;
    let updated: StoredProject | null = null;
    request.onsuccess = () => {
      if (!request.result) return;
      updated = {
        ...request.result,
        stage: "generated",
        processingStatus: "complete",
        generationError: null,
        generationVersions: [...(request.result.generationVersions ?? []), version],
        updatedAt: new Date().toISOString(),
      };
      store.put(updated);
    };
    transaction.oncomplete = () => {
      database.close();
      resolve(updated);
    };
    transaction.onerror = () => {
      database.close();
      reject(transaction.error ?? new Error("Could not save this generation version locally."));
    };
    transaction.onabort = () => {
      database.close();
      reject(transaction.error ?? new Error("Could not save this generation version locally."));
    };
  });
}
