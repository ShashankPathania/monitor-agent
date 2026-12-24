import type {
  Change,
  Diff,
  Site,
  SiteHistory,
  Stats,
  TokenResponse,
  AdminUser,
  AdminSite,
  CurrentUser,
  ApprovalActionResult,
  ApprovalRequest,
  SiteIntegrations,
  SiteIntegrationsUpdate,
  UserIntegration,
  ApiKeyIntegrationCreate,
  OAuthStartResponse,
  IntegrationTestResponse,
  IntegrationResourceList,
  AutomationOverview,
  AdminAutomationStatus,
  GlobalPauseResponse,
  Workflow,
  WorkflowDefinitionJson,
  WorkflowRun,
  WorkflowTemplate,
  WorkflowVariableCatalog,
  WorkflowVersion,
} from "./types";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000";

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  const token = typeof window === "undefined" ? null : localStorage.getItem("token");
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(`${API_URL}${path}`, { ...init, headers });
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = payload && typeof payload.detail === "string"
      ? payload.detail
      : payload && Array.isArray(payload.detail)
        ? payload.detail.map((item: { msg?: string }) => item.msg || "Invalid value").join("; ")
        : `Request failed (${response.status})`;
    throw new Error(detail);
  }
  return payload as T;
}

export const api = {
  register(email: string, password: string) {
    return request<TokenResponse>("/auth/register", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
  },

  login(email: string, password: string) {
    const body = new URLSearchParams({ username: email, password });
    return request<TokenResponse>("/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body,
    });
  },

  currentUser() {
    return request<CurrentUser>("/auth/me");
  },

  listSites() {
    return request<Site[]>("/api/monitor/sites");
  },

  createSite(site: {
    instruction: string;
    threshold: number;
    use_case: string;
    tags: string[];
    schedule_cron: string;
  }) {
    return request<Site>("/api/monitor/sites", {
      method: "POST",
      body: JSON.stringify(site),
    });
  },

  updateSite(id: number, changes: Partial<{
    threshold: number;
    use_case: string;
    tags: string[];
    schedule_cron: string;
    active: boolean;
  }>) {
    return request<Site>(`/api/monitor/sites/${id}`, {
      method: "PUT",
      body: JSON.stringify(changes),
    });
  },

  deleteSite(id: number) {
    return request<void>(`/api/monitor/sites/${id}`, { method: "DELETE" });
  },

  triggerCheck(id: number) {
    return request<{ status: string; site_id: number }>(`/api/monitor/sites/${id}/trigger`, {
      method: "POST",
    });
  },

  getSiteHistory(id: number) {
    return request<SiteHistory>(`/api/monitor/sites/${id}/history`);
  },

  getDiff(id: number) {
    return request<Diff>(`/api/monitor/changes/${id}/diff`);
  },

  listChanges(limit = 50) {
    return request<Change[]>(`/api/monitor/changes?limit=${limit}`);
  },

  getStats() {
    return request<Stats>("/api/monitor/stats");
  },

  listAdminUsers() {
    return request<AdminUser[]>("/api/admin/users");
  },

  listAdminSites() {
    return request<AdminSite[]>("/api/admin/sites");
  },

  deleteAdminUser(id: number) {
    return request<void>(`/api/admin/users/${id}`, { method: "DELETE" });
  },

  deleteAdminSite(id: number) {
    return request<void>(`/api/admin/sites/${id}`, { method: "DELETE" });
  },

  listWorkflows() {
    return request<Workflow[]>("/api/workflows");
  },

  createWorkflow(body: {
    name: string;
    description?: string;
    site_id?: number | null;
    enabled?: boolean;
    definition?: WorkflowDefinitionJson;
  }) {
    return request<Workflow>("/api/workflows", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  getWorkflow(id: number) {
    return request<Workflow>(`/api/workflows/${id}`);
  },

  updateWorkflow(
    id: number,
    changes: Partial<{
      name: string;
      description: string;
      site_id: number | null;
      enabled: boolean;
    }>,
  ) {
    return request<Workflow>(`/api/workflows/${id}`, {
      method: "PUT",
      body: JSON.stringify(changes),
    });
  },

  deleteWorkflow(id: number) {
    return request<void>(`/api/workflows/${id}`, { method: "DELETE" });
  },

  listWorkflowVersions(workflowId: number) {
    return request<WorkflowVersion[]>(`/api/workflows/${workflowId}/versions`);
  },

  createWorkflowVersion(workflowId: number, definition: WorkflowDefinitionJson) {
    return request<WorkflowVersion>(`/api/workflows/${workflowId}/versions`, {
      method: "POST",
      body: JSON.stringify({ definition }),
    });
  },

  publishWorkflowVersion(workflowId: number, versionId: number) {
    return request<WorkflowVersion>(
      `/api/workflows/${workflowId}/versions/${versionId}/publish`,
      { method: "POST" },
    );
  },

  runWorkflow(
    workflowId: number,
    initialContext: Record<string, unknown> = {},
    idempotencyKey?: string,
  ) {
    return request<WorkflowRun>(`/api/workflows/${workflowId}/run`, {
      method: "POST",
      body: JSON.stringify({
        initial_context: initialContext,
        ...(idempotencyKey ? { idempotency_key: idempotencyKey } : {}),
      }),
    });
  },

  listWorkflowRuns(workflowId: number) {
    return request<WorkflowRun[]>(`/api/workflows/${workflowId}/runs`);
  },

  getWorkflowRun(runId: string) {
    return request<WorkflowRun>(`/api/workflows/runs/${encodeURIComponent(runId)}`);
  },

  listApprovals(status?: string) {
    const qs = status ? `?status=${encodeURIComponent(status)}` : "";
    return request<ApprovalRequest[]>(`/api/approvals${qs}`);
  },

  approveApproval(id: number) {
    return request<ApprovalActionResult>(`/api/approvals/${id}/approve`, {
      method: "POST",
    });
  },

  rejectApproval(id: number) {
    return request<ApprovalRequest>(`/api/approvals/${id}/reject`, {
      method: "POST",
    });
  },

  getSiteIntegrations(siteId: number) {
    return request<SiteIntegrations>(`/api/integrations/sites/${siteId}`);
  },

  updateSiteIntegrations(siteId: number, body: SiteIntegrationsUpdate) {
    return request<SiteIntegrations>(`/api/integrations/sites/${siteId}`, {
      method: "PUT",
      body: JSON.stringify(body),
    });
  },

  listUserIntegrations() {
    return request<UserIntegration[]>("/api/user-integrations");
  },

  deleteUserIntegration(integrationId: number) {
    return request<void>(`/api/user-integrations/${integrationId}`, {
      method: "DELETE",
    });
  },

  createApiKeyIntegration(body: ApiKeyIntegrationCreate) {
    return request<UserIntegration>("/api/user-integrations/api-key", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  testUserIntegration(integrationId: number) {
    return request<IntegrationTestResponse>(
      `/api/user-integrations/${integrationId}/test`,
      { method: "POST" },
    );
  },

  startGoogleSheetsOAuth(body?: {
    redirect_after?: string;
    include_drive_discovery?: boolean;
  }) {
    return request<OAuthStartResponse>(
      "/api/user-integrations/google_sheets/oauth/start",
      {
        method: "POST",
        body: JSON.stringify(body ?? {}),
      },
    );
  },

  startGmailOAuth(body?: { redirect_after?: string }) {
    return request<OAuthStartResponse>(
      "/api/user-integrations/gmail/oauth/start",
      {
        method: "POST",
        body: JSON.stringify(body ?? {}),
      },
    );
  },

  listIntegrationResources<T = Record<string, unknown>>(
    integrationId: number,
    params: {
      resource_type:
        | "spreadsheets"
        | "worksheets"
        | "channels"
        | "databases"
        | "pages"
        | "repositories"
        | "issues";
      parent_id?: string;
      query?: string;
      page_token?: string;
      page_size?: number;
    },
  ) {
    const search = new URLSearchParams();
    search.set("resource_type", params.resource_type);
    if (params.parent_id) search.set("parent_id", params.parent_id);
    if (params.query) search.set("query", params.query);
    if (params.page_token) search.set("page_token", params.page_token);
    if (params.page_size) search.set("page_size", String(params.page_size));
    return request<IntegrationResourceList<T>>(
      `/api/user-integrations/${integrationId}/resources?${search.toString()}`,
    );
  },

  getAutomationOverview(runsLimit = 25) {
    return request<AutomationOverview>(
      `/api/automation/overview?runs_limit=${encodeURIComponent(String(runsLimit))}`,
    );
  },

  pauseAllAutomations() {
    return request<GlobalPauseResponse>("/api/automation/pause-all", {
      method: "POST",
    });
  },

  resumeAllAutomations() {
    return request<GlobalPauseResponse>("/api/automation/resume-all", {
      method: "POST",
    });
  },

  cancelWorkflowRun(runId: string, reason?: string) {
    return request<WorkflowRun>(
      `/api/workflows/runs/${encodeURIComponent(runId)}/cancel`,
      {
        method: "POST",
        body: JSON.stringify(reason ? { reason } : {}),
      },
    );
  },

  getPlatformAutomationStatus() {
    return request<AdminAutomationStatus>("/api/admin/automation/status");
  },

  pausePlatformAutomations() {
    return request<AdminAutomationStatus>("/api/admin/automation/pause-all", {
      method: "POST",
    });
  },

  resumePlatformAutomations() {
    return request<AdminAutomationStatus>("/api/admin/automation/resume-all", {
      method: "POST",
    });
  },

  listWorkflowTemplates() {
    return request<WorkflowTemplate[]>("/api/workflows/templates");
  },

  getWorkflowVariables(
    workflowId: number,
    body?: {
      definition?: WorkflowDefinitionJson;
      target_node_id?: string | null;
      site_id?: number | null;
      expressions?: string[];
    },
  ) {
    return request<WorkflowVariableCatalog>(`/api/workflows/${workflowId}/variables`, {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    });
  },

  getDraftWorkflowVariables(body?: {
    definition?: WorkflowDefinitionJson;
    target_node_id?: string | null;
    site_id?: number | null;
    expressions?: string[];
  }) {
    return request<WorkflowVariableCatalog>("/api/workflows/draft/variables", {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    });
  },
};

export function streamChanges(onEvent: (event: unknown) => void): () => void {
  if (typeof window === "undefined") return () => {};
  const token = localStorage.getItem("token");
  if (!token) return () => {};

  const source = new EventSource(
    `${API_URL}/api/monitor/stream?token=${encodeURIComponent(token)}`,
  );
  source.onmessage = (event) => {
    try {
      onEvent(JSON.parse(event.data));
    } catch {
      // Ignore malformed server events; the normal API remains usable.
    }
  };
  return () => source.close();
}
