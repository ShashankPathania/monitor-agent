"use client";

import Link from "next/link";
import { AlertCircle, Loader2, Webhook } from "lucide-react";
import type { WorkflowDefinitionJson } from "@/lib/types";
import { validateColumnTemplates } from "@/lib/workflowVariables";
import { VariableInputField } from "./VariableInputField";
import { useWorkflowVariableCatalog } from "./useWorkflowVariableCatalog";

interface WebhookActionConfigProps {
  payload: Record<string, unknown>;
  onChange: (nextPayload: Record<string, unknown>) => void;
  workflowId?: number;
  definition?: WorkflowDefinitionJson;
  currentNodeId?: string;
}

export function WebhookActionConfig({
  payload,
  onChange,
  workflowId,
  definition,
  currentNodeId,
}: WebhookActionConfigProps) {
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
    "webhook",
  );

  const integrationId =
    typeof payload.integration_id === "number"
      ? payload.integration_id
      : undefined;
  const method =
    typeof payload.method === "string" ? payload.method : "POST";
  const url = typeof payload.url === "string" ? payload.url : "";
  const bodyStr =
    typeof payload.body === "string"
      ? payload.body
      : typeof payload.body === "object" && payload.body !== null
        ? JSON.stringify(payload.body, null, 2)
        : "";
  const headersJson =
    typeof payload.headers === "object" && payload.headers !== null
      ? JSON.stringify(payload.headers, null, 2)
      : "";
  const queryJson =
    typeof payload.query_params === "object" && payload.query_params !== null
      ? JSON.stringify(payload.query_params, null, 2)
      : "";

  const patch = (next: Record<string, unknown>) =>
    onChange({ ...payload, ...next });

  const validationErrors: string[] = [];
  if (!integrationId && !url.trim()) {
    validationErrors.push(
      "Select a Webhook connection or enter a target HTTPS URL.",
    );
  }
  validationErrors.push(...validateColumnTemplates(url, catalog));
  validationErrors.push(...validateColumnTemplates(bodyStr, catalog));

  return (
    <div className="space-y-3 rounded-md border bg-muted/20 p-3 text-xs">
      <div className="flex items-center gap-1.5 font-medium text-teal-700 dark:text-teal-300">
        <Webhook className="h-4 w-4" />
        Webhook Request Configuration
      </div>

      <div className="space-y-1">
        <label className="block font-medium text-[11px]">
          Saved Webhook Connection (optional if URL set)
        </label>
        {loadingAccounts ? (
          <div className="flex items-center gap-1.5 text-muted-foreground">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            Loading webhook connections...
          </div>
        ) : accountsError ? (
          <p className="text-destructive">{accountsError}</p>
        ) : accounts.length === 0 ? (
          <div className="rounded border border-amber-500/40 bg-amber-500/10 p-2 text-amber-800 dark:text-amber-300">
            No saved webhook yet.{" "}
            <Link href="/integrations" className="underline font-medium">
              Add one in Integrations
            </Link>{" "}
            or enter a public URL below.
          </div>
        ) : (
          <select
            className="w-full rounded border border-input bg-background px-2 py-1.5"
            value={integrationId ?? ""}
            onChange={(e) =>
              patch({ integration_id: Number(e.target.value) || undefined })
            }
          >
            <option value="">Use URL below (no saved auth)</option>
            {accounts.map((acc) => (
              <option key={acc.id} value={acc.id}>
                {acc.display_name} ({acc.status})
              </option>
            ))}
          </select>
        )}
      </div>

      <div className="space-y-1">
        <label className="block font-medium text-[11px]">HTTP Method</label>
        <select
          className="w-full rounded border border-input bg-background px-2 py-1.5"
          value={method}
          onChange={(e) => patch({ method: e.target.value })}
        >
          <option value="POST">POST</option>
          <option value="PUT">PUT</option>
          <option value="PATCH">PATCH</option>
          <option value="GET">GET</option>
          <option value="DELETE">DELETE</option>
        </select>
      </div>

      <VariableInputField
        label="Endpoint URL Override"
        value={url}
        onChange={(v) => patch({ url: v })}
        placeholder={
          integrationId
            ? "Optional override (uses saved endpoint URL)"
            : "https://api.example.com/webhook"
        }
        catalog={catalog}
        previewContext={activePreviewContext}
        loadingCatalog={loadingCatalog}
        monospace
      />

      {method !== "GET" && (
        <VariableInputField
          label="JSON Body"
          multiline
          rows={4}
          monospace
          value={bodyStr}
          onChange={(v) => {
            try {
              const parsed = v.trim() ? JSON.parse(v) : undefined;
              patch({ body: parsed ?? v });
            } catch {
              patch({ body: v });
            }
          }}
          placeholder='{"site": "{{site.url}}", "summary": "{{analysis.summary}}"}'
          catalog={catalog}
          previewContext={activePreviewContext}
          loadingCatalog={loadingCatalog}
        />
      )}

      <div className="space-y-1">
        <label className="block font-medium text-[11px]">
          Headers (JSON, optional)
        </label>
        <textarea
          rows={2}
          className="w-full rounded border border-input bg-background p-2 font-mono text-[11px]"
          placeholder='{"X-Custom": "{{run_id}}"}'
          value={headersJson}
          onChange={(e) => {
            try {
              const parsed = e.target.value.trim()
                ? JSON.parse(e.target.value)
                : {};
              patch({ headers: parsed });
            } catch {
              // wait for valid JSON
            }
          }}
        />
      </div>

      <div className="space-y-1">
        <label className="block font-medium text-[11px]">
          Query Parameters (JSON, optional)
        </label>
        <textarea
          rows={2}
          className="w-full rounded border border-input bg-background p-2 font-mono text-[11px]"
          placeholder='{"source": "monitor-agent"}'
          value={queryJson}
          onChange={(e) => {
            try {
              const parsed = e.target.value.trim()
                ? JSON.parse(e.target.value)
                : {};
              patch({ query_params: parsed });
            } catch {
              // wait for valid JSON
            }
          }}
        />
      </div>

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
