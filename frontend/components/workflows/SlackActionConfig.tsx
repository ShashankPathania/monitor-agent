"use client";

import { useState } from "react";
import Link from "next/link";
import { AlertCircle, Loader2, MessageSquare, RefreshCw } from "lucide-react";
import { api } from "@/lib/api";
import type { WorkflowDefinitionJson } from "@/lib/types";
import { validateColumnTemplates } from "@/lib/workflowVariables";
import { Button } from "@/components/ui/button";
import { VariableInputField } from "./VariableInputField";
import { useWorkflowVariableCatalog } from "./useWorkflowVariableCatalog";

interface SlackActionConfigProps {
  payload: Record<string, unknown>;
  onChange: (nextPayload: Record<string, unknown>) => void;
  workflowId?: number;
  definition?: WorkflowDefinitionJson;
  currentNodeId?: string;
}

export function SlackActionConfig({
  payload,
  onChange,
  workflowId,
  definition,
  currentNodeId,
}: SlackActionConfigProps) {
  const {
    accounts,
    loadingAccounts,
    accountsError,
    catalog,
    loadingCatalog,
    activePreviewContext,
  } = useWorkflowVariableCatalog(
    workflowId,
    definition,
    currentNodeId,
    "slack",
  );

  const [channels, setChannels] = useState<{ id: string; name: string }[]>([]);
  const [loadingChannels, setLoadingChannels] = useState(false);
  const [channelError, setChannelError] = useState<string | null>(null);

  const integrationId =
    typeof payload.integration_id === "number"
      ? payload.integration_id
      : undefined;
  const channel = typeof payload.channel === "string" ? payload.channel : "";
  const message =
    typeof payload.text === "string"
      ? payload.text
      : typeof payload.message === "string"
        ? payload.message
        : "";
  const url = typeof payload.url === "string" ? payload.url : "";

  const selectedAcc = accounts.find((a) => a.id === integrationId);
  const isBotMode = selectedAcc?.auth_type === "bot_token";

  const patch = (next: Record<string, unknown>) =>
    onChange({ ...payload, ...next });

  const loadChannels = async () => {
    if (!integrationId) return;
    setLoadingChannels(true);
    setChannelError(null);
    try {
      const res = await api.listIntegrationResources<{ id: string; name: string }>(
        integrationId,
        { resource_type: "channels" },
      );
      setChannels(res.items);
    } catch (err) {
      setChannelError(
        err instanceof Error ? err.message : "Failed to load Slack channels",
      );
    } finally {
      setLoadingChannels(false);
    }
  };

  const validationErrors: string[] = [];
  if (!integrationId) validationErrors.push("Select a connected Slack workspace.");
  if (isBotMode && !channel.trim()) {
    validationErrors.push("Select or enter a Slack channel.");
  }
  if (!message.trim()) validationErrors.push("Message text is required.");
  validationErrors.push(...validateColumnTemplates(message, catalog));
  validationErrors.push(...validateColumnTemplates(url, catalog));

  return (
    <div className="space-y-3 rounded-md border bg-muted/20 p-3 text-xs">
      <div className="flex items-center gap-1.5 font-medium text-purple-700 dark:text-purple-300">
        <MessageSquare className="h-4 w-4" />
        Slack Configuration
      </div>

      <div className="space-y-1">
        <label className="block font-medium text-[11px]">
          Slack Connection <span className="text-destructive">*</span>
        </label>
        {loadingAccounts ? (
          <div className="flex items-center gap-1.5 text-muted-foreground">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            Loading Slack connections...
          </div>
        ) : accountsError ? (
          <p className="text-destructive">{accountsError}</p>
        ) : accounts.length === 0 ? (
          <div className="rounded border border-amber-500/40 bg-amber-500/10 p-2 text-amber-800 dark:text-amber-300">
            No Slack account connected.{" "}
            <Link href="/integrations" className="underline font-medium">
              Connect Slack in Integrations
            </Link>
          </div>
        ) : (
          <select
            className="w-full rounded border border-input bg-background px-2 py-1.5"
            value={integrationId ?? ""}
            onChange={(e) => {
              setChannels([]);
              patch({ integration_id: Number(e.target.value) || undefined });
            }}
          >
            <option value="">Select Slack connection...</option>
            {accounts.map((acc) => (
              <option key={acc.id} value={acc.id}>
                {acc.display_name} ({acc.auth_type})
              </option>
            ))}
          </select>
        )}
      </div>

      {isBotMode && (
        <div className="space-y-1.5">
          <div className="flex items-center justify-between">
            <label className="font-medium text-[11px]">
              Channel <span className="text-destructive">*</span>
            </label>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-6 px-1.5 text-[10px]"
              disabled={loadingChannels}
              onClick={() => void loadChannels()}
            >
              <RefreshCw
                className={`mr-1 h-3 w-3 ${loadingChannels ? "animate-spin" : ""}`}
              />
              Load Channels
            </Button>
          </div>
          {channels.length > 0 ? (
            <select
              className="w-full rounded border border-input bg-background px-2 py-1.5"
              value={channel}
              onChange={(e) => patch({ channel: e.target.value })}
            >
              <option value="">Select channel...</option>
              {channels.map((ch) => (
                <option key={ch.id} value={ch.id}>
                  {ch.name} ({ch.id})
                </option>
              ))}
            </select>
          ) : (
            <input
              type="text"
              className="w-full rounded border border-input bg-background px-2 py-1.5"
              value={channel}
              placeholder="Channel ID (e.g. C01234567) or #general"
              onChange={(e) => patch({ channel: e.target.value })}
            />
          )}
          {channelError && (
            <p className="text-[10px] text-destructive">{channelError}</p>
          )}
        </div>
      )}

      <VariableInputField
        label="Message"
        required
        multiline
        rows={3}
        value={message}
        onChange={(v) => patch({ text: v, message: v })}
        placeholder="Price alert: {{analysis.summary}}"
        catalog={catalog}
        previewContext={activePreviewContext}
        loadingCatalog={loadingCatalog}
      />

      <VariableInputField
        label="Site URL Reference (optional)"
        value={url}
        onChange={(v) => patch({ url: v })}
        placeholder="{{site.url}}"
        catalog={catalog}
        previewContext={activePreviewContext}
        loadingCatalog={loadingCatalog}
      />

      {validationErrors.length > 0 && (
        <div className="rounded border border-destructive/40 bg-destructive/10 p-2 text-[11px] text-destructive space-y-0.5">
          <div className="flex items-center gap-1 font-medium">
            <AlertCircle className="h-3.5 w-3.5" />
            Configuration incomplete
          </div>
          {validationErrors.map((err, i) => (
            <div key={`${err}-${i}`}>• {err}</div>
          ))}
        </div>
      )}
    </div>
  );
}
