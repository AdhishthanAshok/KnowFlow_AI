export type RoleType = "admin" | "member" | "viewer";

export interface RegisterRequest {
  email: string;
  password: string;
  full_name: string;
  tenant_name: string;
}

export interface LoginRequest {
  email: string;
  password: string;
  tenant_slug?: string;
  tenant_id?: string;
}

export interface SwitchTenantRequest {
  tenant_id?: string;
  tenant_slug?: string;
}

export interface RefreshRequest {
  refresh_token: string;
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: "bearer";
  tenant_id: string;
  role: RoleType;
}

export interface WorkspaceMembership {
  tenant_id: string;
  tenant_slug: string;
  tenant_name: string;
  role: RoleType;
}

export interface AuthMeResponse {
  user_id: string;
  email: string;
  full_name: string;
  tenant_id: string;
  tenant_slug: string;
  tenant_name: string;
  role: RoleType;
  memberships: WorkspaceMembership[];
}

export interface ApiErrorPayload {
  error_code: string;
  message: string;
  request_id?: string | null;
}

export interface StoredSession {
  accessToken: string;
  refreshToken: string;
  tenantId: string;
  role: RoleType;
}

const SESSION_STORAGE_KEY = "knowflow.session.v1";
const SESSION_COOKIE_NAME = "knowflow_session";

const RAW_API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL ??
  (process.env.NODE_ENV === "production" ? "/" : "http://localhost:8000");

const TRIMMED_API_BASE_URL = RAW_API_BASE_URL.trim();
export const API_BASE_URL =
  TRIMMED_API_BASE_URL === "" || TRIMMED_API_BASE_URL === "/"
    ? ""
    : TRIMMED_API_BASE_URL.replace(/\/+$/, "");

export class ApiError extends Error {
  readonly status: number;
  readonly errorCode: string;
  readonly requestId: string | null;

  constructor(
    message: string,
    options: {
      status: number;
      errorCode?: string;
      requestId?: string | null;
    }
  ) {
    super(message);
    this.name = "ApiError";
    this.status = options.status;
    this.errorCode = options.errorCode ?? `HTTP_${options.status}`;
    this.requestId = options.requestId ?? null;
  }
}

export function getStoredSession(): StoredSession | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    const raw = window.localStorage.getItem(SESSION_STORAGE_KEY);
    if (!raw) {
      return null;
    }
    const parsed = JSON.parse(raw) as Partial<StoredSession>;
    if (!parsed.accessToken || !parsed.refreshToken || !parsed.tenantId || !parsed.role) {
      return null;
    }
    return {
      accessToken: parsed.accessToken,
      refreshToken: parsed.refreshToken,
      tenantId: parsed.tenantId,
      role: parsed.role,
    };
  } catch {
    return null;
  }
}

export function saveStoredSession(tokens: TokenResponse): StoredSession {
  const session: StoredSession = {
    accessToken: tokens.access_token,
    refreshToken: tokens.refresh_token,
    tenantId: tokens.tenant_id,
    role: tokens.role,
  };
  if (typeof window !== "undefined") {
    window.localStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify(session));
    document.cookie = `${SESSION_COOKIE_NAME}=1; path=/; SameSite=Lax`;
  }
  return session;
}

export function clearStoredSession(): void {
  if (typeof window !== "undefined") {
    window.localStorage.removeItem(SESSION_STORAGE_KEY);
    document.cookie = `${SESSION_COOKIE_NAME}=; path=/; Max-Age=0; SameSite=Lax`;
  }
}

type UnauthorizedHandler = () => void;
let unauthorizedHandler: UnauthorizedHandler | null = null;
let inFlightRefresh: Promise<StoredSession | null> | null = null;

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler;
}

async function parseErrorResponse(response: Response): Promise<ApiError> {
  const headerRequestId = response.headers.get("X-Request-ID");
  try {
    const data = (await response.json()) as Partial<ApiErrorPayload>;
    if (data && typeof data.message === "string") {
      return new ApiError(data.message, {
        status: response.status,
        errorCode:
          typeof data.error_code === "string"
            ? data.error_code
            : `HTTP_${response.status}`,
        requestId:
          typeof data.request_id === "string"
            ? data.request_id
            : headerRequestId,
      });
    }
  } catch {
    // Fallback below when response body is not JSON
  }

  return new ApiError(
    response.statusText || "Request failed. Please try again.",
    {
      status: response.status,
      errorCode: `HTTP_${response.status}`,
      requestId: headerRequestId,
    }
  );
}

async function refreshSessionTokens(): Promise<StoredSession | null> {
  if (inFlightRefresh) {
    return inFlightRefresh;
  }

  const current = getStoredSession();
  if (!current?.refreshToken) {
    clearStoredSession();
    return null;
  }

  inFlightRefresh = (async () => {
    try {
      const response = await fetch(`${API_BASE_URL}/api/v1/auth/refresh`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          refresh_token: current.refreshToken,
        } satisfies RefreshRequest),
      });

      if (!response.ok) {
        clearStoredSession();
        return null;
      }

      const tokens = (await response.json()) as TokenResponse;
      return saveStoredSession(tokens);
    } catch {
      clearStoredSession();
      return null;
    } finally {
      inFlightRefresh = null;
    }
  })();

  return inFlightRefresh;
}

export interface ApiRequestOptions extends Omit<RequestInit, "headers"> {
  headers?: Record<string, string>;
  skipAuth?: boolean;
  retryOnUnauthorized?: boolean;
}

const AUTH_NO_REFRESH_PATHS = new Set([
  "/api/v1/auth/login",
  "/api/v1/auth/register",
  "/api/v1/auth/refresh",
]);

export async function apiRequest<T>(
  path: string,
  options: ApiRequestOptions = {}
): Promise<T> {
  const {
    headers = {},
    skipAuth = false,
    retryOnUnauthorized = true,
    body,
    ...rest
  } = options;

  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  const requestHeaders: Record<string, string> = { ...headers };

  if (body !== undefined && !(body instanceof FormData) && !requestHeaders["Content-Type"]) {
    requestHeaders["Content-Type"] = "application/json";
  }

  if (!skipAuth) {
    const session = getStoredSession();
    if (session?.accessToken) {
      requestHeaders["Authorization"] = `Bearer ${session.accessToken}`;
    }
  }

  const response = await fetch(`${API_BASE_URL}${normalizedPath}`, {
    ...rest,
    headers: requestHeaders,
    body,
  });

  if (
    response.status === 401 &&
    !skipAuth &&
    retryOnUnauthorized &&
    !AUTH_NO_REFRESH_PATHS.has(normalizedPath)
  ) {
    const refreshed = await refreshSessionTokens();
    if (refreshed) {
      return apiRequest<T>(normalizedPath, {
        ...options,
        retryOnUnauthorized: false,
      });
    }
    unauthorizedHandler?.();
  }

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export const authApi = {
  register(payload: RegisterRequest): Promise<TokenResponse> {
    return apiRequest<TokenResponse>("/api/v1/auth/register", {
      method: "POST",
      body: JSON.stringify(payload),
      skipAuth: true,
    });
  },

  login(payload: LoginRequest): Promise<TokenResponse> {
    return apiRequest<TokenResponse>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify(payload),
      skipAuth: true,
    });
  },

  refresh(payload: RefreshRequest): Promise<TokenResponse> {
    return apiRequest<TokenResponse>("/api/v1/auth/refresh", {
      method: "POST",
      body: JSON.stringify(payload),
      skipAuth: true,
    });
  },

  me(): Promise<AuthMeResponse> {
    return apiRequest<AuthMeResponse>("/api/v1/auth/me", {
      method: "GET",
    });
  },

  switchTenant(payload: SwitchTenantRequest): Promise<TokenResponse> {
    return apiRequest<TokenResponse>("/api/v1/auth/switch-tenant", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
};

export type DocumentStatus = "PENDING" | "PROCESSING" | "COMPLETED" | "FAILED";

export interface DocumentUploadResponse {
  document_id: string;
  job_id: string;
  status: DocumentStatus;
  duplicate: boolean;
}

export interface DocumentListItem {
  id: string;
  title: string;
  filename: string;
  content_type: string;
  size_bytes: number;
  status: DocumentStatus;
  chunk_count: number;
  created_at: string;
  updated_at: string;
}

export interface DocumentListResponse {
  items: DocumentListItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface IngestionJobResponse {
  id: string;
  document_id: string;
  idempotency_key: string;
  status: DocumentStatus;
  attempt_count: number;
  error_code: string | null;
  error_message: string | null;
  tokens_used: number;
  latency_ms: number;
  estimated_cost_usd: string | number;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface DocumentDetailResponse {
  id: string;
  tenant_id: string;
  uploaded_by: string;
  title: string;
  filename: string;
  content_type: string;
  size_bytes: number;
  file_sha256: string;
  storage_key: string;
  status: DocumentStatus;
  chunk_count: number;
  created_at: string;
  updated_at: string;
  latest_job: IngestionJobResponse | null;
}

export interface DocumentListParams {
  limit?: number;
  offset?: number;
  status?: DocumentStatus;
}

export const documentsApi = {
  list(params: DocumentListParams = {}): Promise<DocumentListResponse> {
    const search = new URLSearchParams();
    if (params.limit !== undefined) {
      search.set("limit", String(params.limit));
    }
    if (params.offset !== undefined) {
      search.set("offset", String(params.offset));
    }
    if (params.status) {
      search.set("status", params.status);
    }
    const query = search.toString();
    return apiRequest<DocumentListResponse>(
      `/api/v1/documents${query ? `?${query}` : ""}`,
      { method: "GET" }
    );
  },

  get(documentId: string): Promise<DocumentDetailResponse> {
    return apiRequest<DocumentDetailResponse>(
      `/api/v1/documents/${encodeURIComponent(documentId)}`,
      { method: "GET" }
    );
  },

  upload(file: File, title?: string): Promise<DocumentUploadResponse> {
    const formData = new FormData();
    formData.append("file", file);
    if (title && title.trim().length > 0) {
      formData.append("title", title.trim());
    }
    return apiRequest<DocumentUploadResponse>("/api/v1/documents", {
      method: "POST",
      body: formData,
    });
  },

  delete(documentId: string): Promise<void> {
    return apiRequest<void>(
      `/api/v1/documents/${encodeURIComponent(documentId)}`,
      { method: "DELETE" }
    );
  },
};

export interface QAQueryRequest {
  question: string;
  top_k?: number;
  document_ids?: string[] | null;
  thread_id?: string | null;
}

export interface QACitation {
  document_id: string;
  document_title: string;
  chunk_id: string;
  chunk_index: number;
  snippet: string;
  score: number;
  semantic_score?: number | null;
  keyword_score?: number | null;
  metadata?: Record<string, unknown>;
}

export interface QATelemetry {
  tokens_used: number;
  latency_ms: number;
  estimated_cost_usd: number;
  embedding_tokens: number;
  llm_tokens: number;
  model?: string | null;
  provider?: string | null;
  retrieved_count: number;
  top_score: number;
}

export interface QAQueryResponse {
  answer: string;
  grounded: boolean;
  refusal_reason?: string | null;
  citations: QACitation[];
  telemetry?: QATelemetry | null;
  thread_id?: string | null;
}

export interface ChatThreadSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface ChatThreadListResponse {
  items: ChatThreadSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface ChatMessageResponse {
  id: string;
  thread_id: string;
  role: "user" | "assistant";
  content: string;
  grounded?: boolean | null;
  refusal_reason?: string | null;
  citations: QACitation[];
  tokens_used: number;
  latency_ms: number;
  estimated_cost_usd: number;
  created_at: string;
}

export interface ChatThreadDetailResponse {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  messages: ChatMessageResponse[];
}

export interface ChatThreadCreateRequest {
  title?: string | null;
}

export interface ChatThreadRenameRequest {
  title: string;
}

export interface ChatThreadListParams {
  limit?: number;
  offset?: number;
}

export const qaApi = {
  query(payload: QAQueryRequest): Promise<QAQueryResponse> {
    return apiRequest<QAQueryResponse>("/api/v1/qa/query", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  listThreads(params: ChatThreadListParams = {}): Promise<ChatThreadListResponse> {
    const search = new URLSearchParams();
    if (params.limit !== undefined) {
      search.set("limit", String(params.limit));
    }
    if (params.offset !== undefined) {
      search.set("offset", String(params.offset));
    }
    const query = search.toString();
    return apiRequest<ChatThreadListResponse>(
      `/api/v1/qa/threads${query ? `?${query}` : ""}`,
      { method: "GET" }
    );
  },

  createThread(payload: ChatThreadCreateRequest = {}): Promise<ChatThreadSummary> {
    return apiRequest<ChatThreadSummary>("/api/v1/qa/threads", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  getThread(threadId: string): Promise<ChatThreadDetailResponse> {
    return apiRequest<ChatThreadDetailResponse>(
      `/api/v1/qa/threads/${encodeURIComponent(threadId)}`,
      { method: "GET" }
    );
  },

  renameThread(
    threadId: string,
    payload: ChatThreadRenameRequest
  ): Promise<ChatThreadSummary> {
    return apiRequest<ChatThreadSummary>(
      `/api/v1/qa/threads/${encodeURIComponent(threadId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      }
    );
  },

  deleteThread(threadId: string): Promise<void> {
    return apiRequest<void>(
      `/api/v1/qa/threads/${encodeURIComponent(threadId)}`,
      { method: "DELETE" }
    );
  },
};

export type WorkflowType = "policy_triage" | "knowledge_to_action";

export type WorkflowRunStatus =
  | "PENDING"
  | "PROCESSING"
  | "AWAITING_APPROVAL"
  | "COMPLETED"
  | "FAILED"
  | "REJECTED";

export type WorkflowStepStatus =
  | "PENDING"
  | "PROCESSING"
  | "COMPLETED"
  | "FAILED"
  | "SKIPPED";

export interface WorkflowStepResponse {
  id: string;
  run_id: string;
  step_index: number;
  step_name: string;
  status: WorkflowStepStatus;
  input_data: Record<string, unknown>;
  output_data: Record<string, unknown> | null;
  tokens_used: number;
  duration_ms: number;
  estimated_cost_usd: string | number;
  error_message: string | null;
  created_at: string;
}

export interface WorkflowRunResponse {
  id: string;
  tenant_id: string;
  triggered_by: string;
  workflow_type: WorkflowType;
  idempotency_key: string;
  status: WorkflowRunStatus;
  max_steps: number;
  current_step: number;
  input_payload: Record<string, unknown>;
  output_payload: Record<string, unknown> | null;
  pending_action_payload: Record<string, unknown> | null;
  approved_by: string | null;
  approved_at: string | null;
  error_code: string | null;
  error_message: string | null;
  total_tokens: number;
  total_latency_ms: number;
  estimated_cost_usd: string | number;
  created_at: string;
  updated_at: string;
  steps: WorkflowStepResponse[];
}

export interface WorkflowRunListParams {
  limit?: number;
  offset?: number;
  status?: WorkflowRunStatus;
}

export interface WorkflowRunListResponse {
  items: WorkflowRunResponse[];
  total: number;
  limit: number;
  offset: number;
}

export interface ApproveWorkflowRunRequest {
  note?: string | null;
}

export interface RejectWorkflowRunRequest {
  reason?: string | null;
}

export interface WorkflowActionResponse {
  run_id: string;
  status: WorkflowRunStatus;
}

export interface CreateWorkflowRunRequest {
  workflow_type: WorkflowType;
  idempotency_key: string;
  input_payload: Record<string, unknown>;
  max_steps?: number;
}

export interface CreateWorkflowRunResponse {
  run_id: string;
  status: WorkflowRunStatus;
}

export const workflowsApi = {
  create(payload: CreateWorkflowRunRequest): Promise<CreateWorkflowRunResponse> {
    return apiRequest<CreateWorkflowRunResponse>("/api/v1/workflows/runs", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  list(params: WorkflowRunListParams = {}): Promise<WorkflowRunListResponse> {
    const search = new URLSearchParams();
    if (params.limit !== undefined) {
      search.set("limit", String(params.limit));
    }
    if (params.offset !== undefined) {
      search.set("offset", String(params.offset));
    }
    if (params.status) {
      search.set("status", params.status);
    }
    const query = search.toString();
    return apiRequest<WorkflowRunListResponse>(
      `/api/v1/workflows/runs${query ? `?${query}` : ""}`,
      { method: "GET" }
    );
  },

  get(runId: string): Promise<WorkflowRunResponse> {
    return apiRequest<WorkflowRunResponse>(
      `/api/v1/workflows/runs/${encodeURIComponent(runId)}`,
      { method: "GET" }
    );
  },

  approve(
    runId: string,
    payload: ApproveWorkflowRunRequest = {}
  ): Promise<WorkflowActionResponse> {
    return apiRequest<WorkflowActionResponse>(
      `/api/v1/workflows/runs/${encodeURIComponent(runId)}/approve`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  reject(
    runId: string,
    payload: RejectWorkflowRunRequest = {}
  ): Promise<WorkflowActionResponse> {
    return apiRequest<WorkflowActionResponse>(
      `/api/v1/workflows/runs/${encodeURIComponent(runId)}/reject`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },
};

export interface TenantProfileResponse {
  id: string;
  name: string;
  slug: string;
  current_role: RoleType;
  created_at: string;
}

export interface MemberResponse {
  user_id: string;
  tenant_id: string;
  email: string;
  full_name: string;
  role: RoleType;
  is_active: boolean;
  created_at: string;
}

export interface MemberListResponse {
  items: MemberResponse[];
  total: number;
}

export interface InviteMemberRequest {
  email: string;
  full_name?: string;
  password?: string;
  role: RoleType;
}

export interface UpdateMemberRoleRequest {
  role: RoleType;
}

export const tenantsApi = {
  getCurrent(): Promise<TenantProfileResponse> {
    return apiRequest<TenantProfileResponse>("/api/v1/tenants/current", {
      method: "GET",
    });
  },

  listMembers(): Promise<MemberListResponse> {
    return apiRequest<MemberListResponse>("/api/v1/tenants/members", {
      method: "GET",
    });
  },

  addMember(payload: InviteMemberRequest): Promise<MemberResponse> {
    return apiRequest<MemberResponse>("/api/v1/tenants/members", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateMemberRole(
    userId: string,
    payload: UpdateMemberRoleRequest
  ): Promise<MemberResponse> {
    return apiRequest<MemberResponse>(
      `/api/v1/tenants/members/${encodeURIComponent(userId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      }
    );
  },

  removeMember(userId: string): Promise<void> {
    return apiRequest<void>(
      `/api/v1/tenants/members/${encodeURIComponent(userId)}`,
      {
        method: "DELETE",
      }
    );
  },
};
