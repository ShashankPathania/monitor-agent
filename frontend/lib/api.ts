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
