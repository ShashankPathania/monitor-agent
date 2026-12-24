"use client";

import Link from "next/link";
import { AlertCircle, Loader2, Mail } from "lucide-react";
import type { WorkflowDefinitionJson } from "@/lib/types";
import { validateColumnTemplates } from "@/lib/workflowVariables";
import { VariableInputField } from "./VariableInputField";
import { useWorkflowVariableCatalog } from "./useWorkflowVariableCatalog";

interface EmailActionConfigProps {
  payload: Record<string, unknown>;
  onChange: (nextPayload: Record<string, unknown>) => void;
  workflowId?: number;
  definition?: WorkflowDefinitionJson;
  currentNodeId?: string;
}

export function EmailActionConfig({
  payload,
  onChange,
  workflowId,
  definition,
  currentNodeId,
}: EmailActionConfigProps) {
  const {
    accounts,
    loadingAccounts,
    accountsError,
    catalog,
    loadingCatalog,
    activePreviewContext,
  } = useWorkflowVariableCatalog(workflowId, definition, currentNodeId, [
    "gmail",
    "email",
  ]);

  const integrationId =
    typeof payload.integration_id === "number"
      ? payload.integration_id
      : undefined;
  const to = typeof payload.to === "string" ? payload.to : typeof payload.recipient === "string" ? payload.recipient : "";
  const cc = typeof payload.cc === "string" ? payload.cc : "";
  const bcc = typeof payload.bcc === "string" ? payload.bcc : "";
  const subject = typeof payload.subject === "string" ? payload.subject : "";
  const body = typeof payload.body === "string" ? payload.body : "";

  const patch = (next: Record<string, unknown>) =>
    onChange({ ...payload, ...next });

  const validationErrors: string[] = [];
  if (!integrationId) validationErrors.push("Select a connected Gmail account.");
  if (!to.trim()) validationErrors.push("Recipient ('To') is required.");
  if (!subject.trim()) validationErrors.push("Subject is required.");
  [to, cc, bcc, subject, body].forEach((val) => {
    validationErrors.push(...validateColumnTemplates(val, catalog));
  });

  return (
    <div className="space-y-3 rounded-md border bg-muted/20 p-3 text-xs">
      <div className="flex items-center gap-1.5 font-medium text-sky-700 dark:text-sky-300">
        <Mail className="h-4 w-4" />
        Gmail / Email Configuration
      </div>

      <div className="space-y-1">
        <label className="block font-medium text-[11px]">
          Gmail Account <span className="text-destructive">*</span>
        </label>
        {loadingAccounts ? (
          <div className="flex items-center gap-1.5 text-muted-foreground">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            Loading connected accounts...
          </div>
        ) : accountsError ? (
          <p className="text-destructive">{accountsError}</p>
        ) : accounts.length === 0 ? (
          <div className="rounded border border-amber-500/40 bg-amber-500/10 p-2 text-amber-800 dark:text-amber-300">
            No Gmail account connected.{" "}
            <Link href="/integrations" className="underline font-medium">
              Connect Gmail in Integrations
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
            <option value="">Select Gmail account...</option>
            {accounts.map((acc) => (
              <option key={acc.id} value={acc.id}>
                {acc.display_name} ({acc.status})
              </option>
            ))}
          </select>
        )}
      </div>

      <VariableInputField
        label="To"
        required
        value={to}
        onChange={(v) => patch({ to: v })}
        placeholder="team@example.com or {{variable}}"
        catalog={catalog}
        previewContext={activePreviewContext}
        loadingCatalog={loadingCatalog}
      />

      <div className="grid grid-cols-2 gap-2">
        <VariableInputField
          label="CC"
          value={cc}
          onChange={(v) => patch({ cc: v })}
          placeholder="Optional"
          catalog={catalog}
          previewContext={activePreviewContext}
          loadingCatalog={loadingCatalog}
        />
        <VariableInputField
          label="BCC"
          value={bcc}
          onChange={(v) => patch({ bcc: v })}
          placeholder="Optional"
          catalog={catalog}
          previewContext={activePreviewContext}
          loadingCatalog={loadingCatalog}
        />
      </div>

      <VariableInputField
        label="Subject"
        required
        value={subject}
        onChange={(v) => patch({ subject: v })}
        placeholder="Alert: {{site.url}} changed"
        catalog={catalog}
        previewContext={activePreviewContext}
        loadingCatalog={loadingCatalog}
      />

      <VariableInputField
        label="Body"
        multiline
        rows={4}
        value={body}
        onChange={(v) => patch({ body: v })}
        placeholder="Summary: {{analysis.summary}}"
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
