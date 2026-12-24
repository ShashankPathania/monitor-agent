"use client";

import Link from "next/link";
import { AlertCircle, Loader2, Workflow } from "lucide-react";
import type { WorkflowDefinitionJson } from "@/lib/types";
import { validateColumnTemplates } from "@/lib/workflowVariables";
import { VariableInputField } from "./VariableInputField";
import { useWorkflowVariableCatalog } from "./useWorkflowVariableCatalog";

interface N8NActionConfigProps {
  payload: Record<string, unknown>;
  onChange: (nextPayload: Record<string, unknown>) => void;
  workflowId?: number;
  definition?: WorkflowDefinitionJson;
  currentNodeId?: string;
}

export function N8NActionConfig({
  payload,
  onChange,
  workflowId,
  definition,
  currentNodeId,
}: N8NActionConfigProps) {
  const {
    accounts,
    loadingAccounts,
    accountsError,
    catalog,
    loadingCatalog,
    activePreviewContext,
  } = useWorkflowVariableCatalog(workflowId, definition, currentNodeId, "n8n");

  const integrationId =
    typeof payload.integration_id === "number"
      ? payload.integration_id
      : undefined;
  const title = typeof payload.title === "string" ? payload.title : "";
  const summary = typeof payload.summary === "string" ? payload.summary : "";
  const eventName =
    typeof payload.event === "string" ? payload.event : "monitor_change";
  const bodyJson =
    typeof payload.body === "object" && payload.body !== null
      ? JSON.stringify(payload.body, null, 2)
      : "";

  const patch = (next: Record<string, unknown>) =>
    onChange({ ...payload, ...next });

  const validationErrors: string[] = [];
  if (!integrationId && !payload.url) {
    validationErrors.push("Select a connected n8n webhook integration.");
  }
  validationErrors.push(...validateColumnTemplates(title, catalog));
  validationErrors.push(...validateColumnTemplates(summary, catalog));

  return (
    <div className="space-y-3 rounded-md border bg-muted/20 p-3 text-xs">
      <div className="flex items-center gap-1.5 font-medium text-orange-700 dark:text-orange-300">
        <Workflow className="h-4 w-4" />
        n8n Workflow Trigger
      </div>

      <div className="space-y-1">
        <label className="block font-medium text-[11px]">
          n8n Connection <span className="text-destructive">*</span>
        </label>
        {loadingAccounts ? (
          <div className="flex items-center gap-1.5 text-muted-foreground">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            Loading n8n connections...
          </div>
        ) : accountsError ? (
          <p className="text-destructive">{accountsError}</p>
        ) : accounts.length === 0 ? (
          <div className="rounded border border-amber-500/40 bg-amber-500/10 p-2 text-amber-800 dark:text-amber-300">
            No n8n webhook connected.{" "}
            <Link href="/integrations" className="underline font-medium">
              Configure n8n in Integrations
            </Link>
          </div>
        ) : (
          <select
            className="w-full rounded border border-input bg-background px-2 py-1.5"
            value={integrationId ?? ""}
            onChange={(e) =>
              patch({ integration_id: Number(e.target.value) || undefined })
            }
          >
            <option value="">Select n8n connection...</option>
            {accounts.map((acc) => (
              <option key={acc.id} value={acc.id}>
                {acc.display_name} ({acc.status})
              </option>
            ))}
          </select>
        )}
      </div>

      <VariableInputField
        label="Event Name"
        value={eventName}
        onChange={(v) => patch({ event: v })}
        placeholder="monitor_change"
        catalog={catalog}
        previewContext={activePreviewContext}
        loadingCatalog={loadingCatalog}
      />

      <VariableInputField
        label="Title"
        value={title}
        onChange={(v) => patch({ title: v })}
        placeholder="Change on {{site.url}}"
        catalog={catalog}
        previewContext={activePreviewContext}
        loadingCatalog={loadingCatalog}
      />

      <VariableInputField
        label="Summary"
        multiline
        rows={3}
        value={summary}
        onChange={(v) => patch({ summary: v })}
        placeholder="{{analysis.summary}}"
        catalog={catalog}
        previewContext={activePreviewContext}
        loadingCatalog={loadingCatalog}
      />

      <div className="space-y-1">
        <label className="block font-medium text-[11px]">
          Custom JSON Body Override (optional)
        </label>
        <textarea
          rows={3}
          className="w-full rounded border border-input bg-background p-2 font-mono text-[11px]"
          placeholder='{"url": "{{site.url}}", "summary": "{{analysis.summary}}"}'
          value={bodyJson}
          onChange={(e) => {
            try {
              const parsed = e.target.value.trim()
                ? JSON.parse(e.target.value)
                : undefined;
              patch({ body: parsed });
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
