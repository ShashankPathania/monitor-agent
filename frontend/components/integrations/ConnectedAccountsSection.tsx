"use client";

import { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  FileSpreadsheet,
  FolderSearch,
  GitBranch,
  KeyRound,
  Link2,
  Loader2,
  Mail,
  MessageSquare,
  NotebookText,
  RefreshCw,
  Trash2,
  Webhook,
  Workflow,
  X,
} from "lucide-react";
import { api } from "@/lib/api";
import type { ApiKeyIntegrationCreate, UserIntegration } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { GoogleSheetsBrowserDialog } from "./GoogleSheetsBrowserDialog";

type TokenProviderKey = "slack" | "notion" | "github" | "n8n" | "webhook";

const PROVIDERS = [
  {
    key: "google_sheets",
    name: "Google Sheets",
    description:
      "Connect your Google account via OAuth 2.0 to browse spreadsheets and worksheets.",
    authKind: "oauth" as const,
    icon: FileSpreadsheet,
  },
  {
    key: "gmail",
    name: "Gmail",
    description:
      "Connect your Google account via OAuth 2.0 to send emails with workflow variables.",
    authKind: "oauth" as const,
    icon: Mail,
  },
  {
    key: "slack",
    name: "Slack",
    description:
      "Connect a Slack Bot Token (xoxb-...) for channel discovery or an incoming webhook URL.",
    authKind: "token" as const,
    icon: MessageSquare,
  },
  {
    key: "notion",
    name: "Notion",
    description:
      "Connect an internal Notion integration token to create/update pages and select databases.",
    authKind: "token" as const,
    icon: NotebookText,
  },
  {
    key: "github",
    name: "GitHub",
    description:
      "Connect a GitHub Personal Access Token to open issues, comment, and list repositories.",
    authKind: "token" as const,
    icon: GitBranch,
  },
  {
    key: "n8n",
    name: "n8n",
    description:
      "Connect an n8n workflow webhook URL with an optional API key.",
    authKind: "token" as const,
    icon: Workflow,
  },
  {
    key: "webhook",
    name: "Custom Webhook",
    description:
      "Configure an HTTP(S) endpoint with optional Bearer, Basic, API Key, or HMAC auth.",
    authKind: "token" as const,
    icon: Webhook,
  },
];

export function ConnectedAccountsSection() {
  const [connections, setConnections] = useState<UserIntegration[]>([]);
  const [loading, setLoading] = useState(true);
  const [banner, setBanner] = useState<{
    type: "success" | "error";
    text: string;
  } | null>(null);
  const [includeDriveDiscovery, setIncludeDriveDiscovery] = useState(true);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [connectingOAuth, setConnectingOAuth] = useState<string | null>(null);

  const [browsingIntegration, setBrowsingIntegration] =
    useState<UserIntegration | null>(null);
  const [configModal, setConfigModal] = useState<TokenProviderKey | null>(null);
  const [formDisplayName, setFormDisplayName] = useState("");
  const [formEndpointUrl, setFormEndpointUrl] = useState("");
  const [formSecret, setFormSecret] = useState("");
  const [formAuthType, setFormAuthType] = useState<
    "none" | "bearer" | "basic" | "hmac_sha256" | "api_key_header"
  >("none");
  const [savingConfig, setSavingConfig] = useState(false);

  const loadConnections = useCallback(async () => {
    setLoading(true);
    try {
      const list = await api.listUserIntegrations();
      setConnections(list);
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof Error
            ? err.message
            : "Failed to load connected accounts",
      });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadConnections();
    if (typeof window !== "undefined") {
      const params = new URLSearchParams(window.location.search);
      const connected = params.get("connected");
      const error = params.get("error");
      if (connected) {
        setBanner({
          type: "success",
          text: `Connected ${connected.replace("_", " ")} account successfully.`,
        });
      } else if (error) {
        setBanner({ type: "error", text: `Connection failed: ${error}` });
      }
    }
  }, [loadConnections]);

  const handleConnectOAuth = async (provider: "google_sheets" | "gmail") => {
    setConnectingOAuth(provider);
    setBanner(null);
    try {
      const res =
        provider === "google_sheets"
          ? await api.startGoogleSheetsOAuth({
              redirect_after: "/integrations?connected=google_sheets",
              include_drive_discovery: includeDriveDiscovery,
            })
          : await api.startGmailOAuth({
              redirect_after: "/integrations?connected=gmail",
            });
      window.location.href = res.auth_url;
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof Error
            ? err.message
            : `Failed to start ${provider} OAuth`,
      });
      setConnectingOAuth(null);
    }
  };

  const handleTest = async (integration: UserIntegration) => {
    setBusyId(integration.id);
    setBanner(null);
    try {
      const res = await api.testUserIntegration(integration.id);
      setBanner({
        type: "success",
        text: `Verified ${res.provider} connection (${res.display_name}).`,
      });
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof Error ? err.message : "Connection test failed",
      });
    } finally {
      setBusyId(null);
    }
  };

  const handleDisconnect = async (integration: UserIntegration) => {
    setBusyId(integration.id);
    setBanner(null);
    try {
      await api.deleteUserIntegration(integration.id);
      setConnections((prev) => prev.filter((c) => c.id !== integration.id));
      setBanner({
        type: "success",
        text: `Disconnected ${integration.display_name}.`,
      });
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof Error
            ? err.message
            : "Failed to disconnect integration",
      });
    } finally {
      setBusyId(null);
    }
  };

  const openConfigModal = (provider: TokenProviderKey) => {
    setConfigModal(provider);
    setFormDisplayName("");
    setFormEndpointUrl("");
    setFormSecret("");
    setFormAuthType("none");
  };

  const handleSaveConfig = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!configModal) return;
    setSavingConfig(true);
    setBanner(null);
    try {
      const payload: ApiKeyIntegrationCreate = {
        provider: configModal,
        display_name: formDisplayName.trim(),
      };
      if (formEndpointUrl.trim()) {
        payload.endpoint_url = formEndpointUrl.trim();
      }
      if (configModal === "webhook") {
        payload.webhook_auth_type = formAuthType;
        if (formSecret.trim()) payload.webhook_secret = formSecret.trim();
      } else {
        if (formSecret.trim()) payload.api_key = formSecret.trim();
      }
      const created = await api.createApiKeyIntegration(payload);
      setConnections((prev) => [created, ...prev]);
      setConfigModal(null);
      setBanner({
        type: "success",
        text: `Saved ${created.display_name}.`,
      });
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof Error ? err.message : "Failed to save integration",
      });
    } finally {
      setSavingConfig(false);
    }
  };

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">
            Connected Accounts (User-Level)
          </h2>
          <p className="text-sm text-muted-foreground">
            Connect your own external accounts once and reuse them across
            workflows.
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() => void loadConnections()}
          disabled={loading}
        >
          <RefreshCw
            className={`mr-1.5 h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`}
          />
          Refresh
        </Button>
      </div>

      {banner && (
        <div
          className={`rounded-md border px-4 py-2.5 text-sm ${
            banner.type === "success"
              ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
              : "border-destructive/40 bg-destructive/10 text-destructive"
          }`}
        >
          {banner.text}
        </div>
      )}

      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
        {PROVIDERS.map((prov) => {
          const Icon = prov.icon;
          const matching = connections.filter((c) => c.provider === prov.key);

          return (
            <Card key={prov.key}>
              <CardHeader className="pb-3">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Icon className="h-4 w-4 text-primary" />
                    <CardTitle className="text-base">{prov.name}</CardTitle>
                  </div>
                  {matching.length > 0 ? (
                    <Badge variant="default">
                      {matching.length} Connected
                    </Badge>
                  ) : (
                    <Badge variant="secondary">Not Connected</Badge>
                  )}
                </div>
              </CardHeader>
              <CardContent className="space-y-3">
                <p className="text-xs text-muted-foreground">
                  {prov.description}
                </p>

                {matching.length > 0 && (
                  <div className="space-y-2">
                    {matching.map((conn) => (
                      <div
                        key={conn.id}
                        className="rounded-md border bg-muted/30 p-2.5 text-xs space-y-2"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate font-medium">
                            {conn.display_name}
                          </span>
                          <Badge
                            variant={
                              conn.status === "connected"
                                ? "outline"
                                : "destructive"
                            }
                            className="text-[10px]"
                          >
                            {conn.status}
                          </Badge>
                        </div>
                        <div className="flex flex-wrap gap-1.5">
                          {prov.key === "google_sheets" && (
                            <Button
                              size="sm"
                              variant="outline"
                              className="h-7 px-2 text-xs"
                              onClick={() => setBrowsingIntegration(conn)}
                            >
                              <FolderSearch className="mr-1 h-3 w-3" />
                              Browse
                            </Button>
                          )}
                          <Button
                            size="sm"
                            variant="outline"
                            className="h-7 px-2 text-xs"
                            disabled={busyId === conn.id}
                            onClick={() => void handleTest(conn)}
                          >
                            <CheckCircle2 className="mr-1 h-3 w-3" />
                            Test
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            className="h-7 px-2 text-xs text-destructive hover:text-destructive"
                            disabled={busyId === conn.id}
                            onClick={() => void handleDisconnect(conn)}
                          >
                            <Trash2 className="mr-1 h-3 w-3" />
                            Disconnect
                          </Button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}

                {prov.authKind === "oauth" && (
                  <div className="space-y-2 pt-1">
                    {prov.key === "google_sheets" && (
                      <label className="flex items-center gap-2 text-xs text-muted-foreground">
                        <input
                          type="checkbox"
                          checked={includeDriveDiscovery}
                          onChange={(e) =>
                            setIncludeDriveDiscovery(e.target.checked)
                          }
                        />
                        Include Drive spreadsheet discovery scope
                      </label>
                    )}
                    <Button
                      size="sm"
                      className="w-full"
                      disabled={connectingOAuth === prov.key}
                      onClick={() =>
                        void handleConnectOAuth(
                          prov.key as "google_sheets" | "gmail",
                        )
                      }
                    >
                      {connectingOAuth === prov.key ? (
                        <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Link2 className="mr-1.5 h-3.5 w-3.5" />
                      )}
                      {matching.length > 0
                        ? `Connect / Reconnect ${prov.name}`
                        : `Connect ${prov.name}`}
                    </Button>
                  </div>
                )}

                {prov.authKind === "token" && (
                  <Button
                    size="sm"
                    variant="outline"
                    className="w-full"
                    onClick={() =>
                      openConfigModal(prov.key as TokenProviderKey)
                    }
                  >
                    <KeyRound className="mr-1.5 h-3.5 w-3.5" />
                    Connect {prov.name}
                  </Button>
                )}
              </CardContent>
            </Card>
          );
        })}
      </div>

      {browsingIntegration && (
        <GoogleSheetsBrowserDialog
          integration={browsingIntegration}
          onClose={() => setBrowsingIntegration(null)}
        />
      )}

      {configModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <form
            onSubmit={(e) => void handleSaveConfig(e)}
            className="w-full max-w-md space-y-4 rounded-lg border bg-background p-5 shadow-lg"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-base font-semibold">
                Connect{" "}
                {PROVIDERS.find((p) => p.key === configModal)?.name ??
                  configModal}
              </h3>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setConfigModal(null)}
              >
                <X className="h-4 w-4" />
              </Button>
            </div>

            <div className="space-y-1.5">
              <label className="text-xs font-medium">
                Connection Display Name
              </label>
              <input
                type="text"
                required
                value={formDisplayName}
                onChange={(e) => setFormDisplayName(e.target.value)}
                placeholder={`My ${configModal} connection`}
                className="w-full rounded-md border bg-background px-3 py-2 text-sm"
              />
            </div>

            {(configModal === "n8n" ||
              configModal === "webhook" ||
              configModal === "slack") && (
              <div className="space-y-1.5">
                <label className="text-xs font-medium">
                  {configModal === "n8n"
                    ? "n8n Webhook URL"
                    : configModal === "slack"
                      ? "Incoming Webhook URL (optional if Bot Token set)"
                      : "Endpoint URL"}
                </label>
                <input
                  type="url"
                  required={
                    configModal === "n8n" || configModal === "webhook"
                  }
                  value={formEndpointUrl}
                  onChange={(e) => setFormEndpointUrl(e.target.value)}
                  placeholder={
                    configModal === "n8n"
                      ? "https://n8n.example.com/webhook/..."
                      : configModal === "slack"
                        ? "https://hooks.slack.com/services/..."
                        : "https://hooks.example.com/events"
                  }
                  className="w-full rounded-md border bg-background px-3 py-2 text-sm"
                />
              </div>
            )}

            {configModal === "webhook" && (
              <div className="space-y-1.5">
                <label className="text-xs font-medium">
                  Authentication Method
                </label>
                <select
                  value={formAuthType}
                  onChange={(e) =>
                    setFormAuthType(
                      e.target.value as
                        | "none"
                        | "bearer"
                        | "basic"
                        | "hmac_sha256"
                        | "api_key_header",
                    )
                  }
                  className="w-full rounded-md border bg-background px-3 py-2 text-sm"
                >
                  <option value="none">None</option>
                  <option value="bearer">Bearer Token</option>
                  <option value="basic">Basic Auth</option>
                  <option value="hmac_sha256">HMAC-SHA256 Signature</option>
                  <option value="api_key_header">API Key Header</option>
                </select>
              </div>
            )}

            {(configModal !== "webhook" || formAuthType !== "none") && (
              <div className="space-y-1.5">
                <label className="text-xs font-medium">
                  {configModal === "slack"
                    ? "Bot Token (xoxb-... optional if Webhook URL set)"
                    : configModal === "notion"
                      ? "Internal Integration Token (ntn_... / secret_...)"
                      : configModal === "github"
                        ? "Personal Access Token (ghp_... / github_pat_...)"
                        : configModal === "n8n"
                          ? "API Key (optional)"
                          : "Secret / API Key"}
                </label>
                <input
                  type="password"
                  required={
                    configModal === "notion" || configModal === "github"
                  }
                  value={formSecret}
                  onChange={(e) => setFormSecret(e.target.value)}
                  placeholder="Enter secret (stored encrypted, never prefilled)"
                  className="w-full rounded-md border bg-background px-3 py-2 text-sm"
                />
              </div>
            )}

            <div className="flex justify-end gap-2 pt-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setConfigModal(null)}
              >
                Cancel
              </Button>
              <Button type="submit" size="sm" disabled={savingConfig}>
                {savingConfig ? "Saving..." : "Save Connection"}
              </Button>
            </div>
          </form>
        </div>
      )}
    </section>
  );
}
