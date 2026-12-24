"use client";

import { useCallback, useEffect, useState } from "react";
import { Plug, Save } from "lucide-react";
import { api } from "@/lib/api";
import type { Site, SiteIntegrations } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ConnectedAccountsSection } from "@/components/integrations/ConnectedAccountsSection";

const INTEGRATIONS_META = [
  {
    key: "email",
    name: "Email (Gmail SMTP)",
    description: "Send HTML change alerts via configured Gmail SMTP settings.",
    secretField: null,
  },
  {
    key: "slack",
    name: "Slack",
    description: "Post change summaries to a Slack channel via incoming webhook.",
    secretField: "slack_webhook" as const,
    maskedKey: "slack_webhook_masked" as const,
    placeholder: "https://hooks.slack.com/services/...",
  },
  {
    key: "notion",
    name: "Notion",
    description: "Create a Notion page for detected changes.",
    secretField: "notion_token" as const,
    maskedKey: "notion_token_masked" as const,
    placeholder: "secret_...",
  },
  {
    key: "github",
    name: "GitHub",
    description: "Open a GitHub issue when changes occur.",
    secretField: "github_token" as const,
    maskedKey: "github_token_masked" as const,
    placeholder: "ghp_...",
  },
  {
    key: "n8n",
    name: "n8n",
    description: "Trigger an external n8n workflow via webhook.",
    secretField: "n8n_webhook_url" as const,
    maskedKey: "n8n_webhook_url_masked" as const,
    placeholder: "https://n8n.example.com/webhook/...",
  },
  {
    key: "webhook",
    name: "Generic Webhook",
    description: "POST signed JSON payloads to a custom HTTP(S) endpoint.",
    secretField: null,
  },
];

export default function IntegrationsPage() {
  const [sites, setSites] = useState<Site[]>([]);
  const [selectedSiteId, setSelectedSiteId] = useState<number | null>(null);
  const [config, setConfig] = useState<SiteIntegrations | null>(null);
  const [secretInputs, setSecretInputs] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    api
      .listSites()
      .then((list) => {
        setSites(list);
        if (list.length > 0) setSelectedSiteId(list[0].id);
        else setLoading(false);
      })
      .catch((err) => {
        setError(err instanceof Error ? err.message : "Failed to load sites");
        setLoading(false);
      });
  }, []);

  const loadIntegrations = useCallback(async (siteId: number) => {
    setLoading(true);
    setError(null);
    setNotice(null);
    setSecretInputs({});
    try {
      setConfig(await api.getSiteIntegrations(siteId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load integrations");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (selectedSiteId !== null) loadIntegrations(selectedSiteId);
  }, [selectedSiteId, loadIntegrations]);

  function toggleAction(key: string) {
    if (!config) return;
    const enabled = config.actions_enabled.includes(key)
      ? config.actions_enabled.filter((k) => k !== key)
      : [...config.actions_enabled, key];
    setConfig({ ...config, actions_enabled: enabled });
  }

  async function saveChanges() {
    if (!config || selectedSiteId === null) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const payload: Record<string, unknown> = {
        actions_enabled: config.actions_enabled,
      };
      for (const [k, v] of Object.entries(secretInputs)) {
        if (v.trim()) payload[k] = v.trim();
      }
      const updated = await api.updateSiteIntegrations(selectedSiteId, payload);
      setConfig(updated);
      setSecretInputs({});
      setNotice("Integration settings saved. Credentials are encrypted at rest.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save integrations");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="p-6 max-w-5xl mx-auto space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Integrations</h1>
          <p className="text-sm text-muted-foreground">
            Configure per-site action handlers and encrypted credentials.
          </p>
        </div>
        {sites.length > 0 && (
          <div className="flex items-center gap-2">
            <select
              className="rounded-md border border-input bg-background px-3 py-1.5 text-sm"
              value={selectedSiteId ?? ""}
              onChange={(e) => setSelectedSiteId(Number(e.target.value))}
            >
              {sites.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.url || s.instruction.slice(0, 45)}
                </option>
              ))}
            </select>
            <Button size="sm" onClick={saveChanges} disabled={saving || !config}>
              <Save className="h-3.5 w-3.5 mr-1.5" />
              {saving ? "Saving..." : "Save"}
            </Button>
          </div>
        )}
      </div>

      <ConnectedAccountsSection />

      <div className="border-t pt-6">
        <h2 className="text-lg font-semibold">Per-Site Integrations</h2>
        <p className="text-sm text-muted-foreground">
          Site-specific action handlers and encrypted credentials.
        </p>
      </div>

      {error && (
        <div className="rounded-md border border-destructive/40 bg-destructive/10 px-4 py-2.5 text-xs text-destructive">
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded-md border border-emerald-500/40 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-700 dark:text-emerald-300">
          {notice}
        </div>
      )}

      {loading ? (
        <div className="py-12 text-center text-sm text-muted-foreground">
          Loading integrations...
        </div>
      ) : sites.length === 0 ? (
        <Card>
          <CardContent className="py-12 text-center space-y-2">
            <Plug className="h-8 w-8 mx-auto text-muted-foreground" />
            <p className="text-sm font-medium">No monitored sites</p>
            <p className="text-xs text-muted-foreground">
              Add a site first to configure its integrations.
            </p>
          </CardContent>
        </Card>
      ) : (
        config && (
          <div className="grid gap-4 md:grid-cols-2">
            {INTEGRATIONS_META.map((item) => {
              const isEnabled = config.actions_enabled.includes(item.key);
              const masked = item.maskedKey ? config[item.maskedKey] : "";
              const hasSecret = item.secretField ? Boolean(masked) : true;
              return (
                <Card key={item.key}>
                  <CardHeader className="pb-2 flex flex-row items-start justify-between gap-2">
                    <div>
                      <CardTitle className="text-base">{item.name}</CardTitle>
                      <p className="text-xs text-muted-foreground">{item.description}</p>
                    </div>
                    <Badge
                      variant={
                        isEnabled && hasSecret
                          ? "default"
                          : isEnabled
                            ? "outline"
                            : "secondary"
                      }
                    >
                      {isEnabled
                        ? hasSecret
                          ? "Enabled"
                          : "Enabled (No Token)"
                        : "Disabled"}
                    </Badge>
                  </CardHeader>
                  <CardContent className="space-y-3 text-xs">
                    <div className="flex items-center justify-between">
                      <span className="text-muted-foreground">
                        {masked ? `Stored: ${masked}` : "No stored credential"}
                      </span>
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => toggleAction(item.key)}
                      >
                        {isEnabled ? "Disable" : "Enable"}
                      </Button>
                    </div>
                    {item.secretField && (
                      <input
                        type="password"
                        autoComplete="off"
                        className="w-full rounded border border-input bg-background px-2.5 py-1.5 text-xs"
                        placeholder={`Enter new ${item.name} credential (${item.placeholder})`}
                        value={secretInputs[item.secretField] ?? ""}
                        onChange={(e) =>
                          setSecretInputs((prev) => ({
                            ...prev,
                            [item.secretField!]: e.target.value,
                          }))
                        }
                      />
                    )}
                  </CardContent>
                </Card>
              );
            })}
          </div>
        )
      )}
    </div>
  );
}
