"use client";

import { useState } from "react";
import Link from "next/link";
import { AlertCircle, Loader2, NotebookText, RefreshCw } from "lucide-react";
import { api } from "@/lib/api";
import type { WorkflowDefinitionJson } from "@/lib/types";
import { validateColumnTemplates } from "@/lib/workflowVariables";
import { Button } from "@/components/ui/button";
import { VariableInputField } from "./VariableInputField";
import { useWorkflowVariableCatalog } from "./useWorkflowVariableCatalog";

interface NotionActionConfigProps {
  payload: Record<string, unknown>;
  onChange: (nextPayload: Record<string, unknown>) => void;
  workflowId?: number;
  definition?: WorkflowDefinitionJson;
  currentNodeId?: string;
}

export function NotionActionConfig({
  payload,
  onChange,
  workflowId,
  definition,
  currentNodeId,
}: NotionActionConfigProps) {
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
    "notion",
  );

  const [databases, setDatabases] = useState<{ id: string; name: string }[]>([]);
  const [pages, setPages] = useState<{ id: string; name: string }[]>([]);
  const [loadingRes, setLoadingRes] = useState(false);
  const [resError, setResError] = useState<string | null>(null);

  const integrationId =
    typeof payload.integration_id === "number"
      ? payload.integration_id
      : undefined;
  const operation =
    typeof payload.operation === "string" ? payload.operation : "create_page";
  const databaseId =
    typeof payload.database_id === "string" ? payload.database_id : "";
  const pageId = typeof payload.page_id === "string" ? payload.page_id : "";
  const title = typeof payload.title === "string" ? payload.title : "";
  const content = typeof payload.content === "string" ? payload.content : "";
  const propsJson =
    typeof payload.properties === "object" && payload.properties !== null
      ? JSON.stringify(payload.properties, null, 2)
      : "";

  const patch = (next: Record<string, unknown>) =>
    onChange({ ...payload, ...next });

  const loadResources = async (resourceType: "databases" | "pages") => {
    if (!integrationId) return;
    setLoadingRes(true);
    setResError(null);
    try {
      const res = await api.listIntegrationResources<{ id: string; name: string }>(
        integrationId,
        { resource_type: resourceType },
      );
      if (resourceType === "databases") setDatabases(res.items);
      else setPages(res.items);
    } catch (err) {
      setResError(
        err instanceof Error ? err.message : `Failed to load Notion ${resourceType}`,
      );
    } finally {
      setLoadingRes(false);
    }
  };

  const validationErrors: string[] = [];
  if (!integrationId) validationErrors.push("Select a connected Notion account.");
  if (operation === "create_page" && !databaseId.trim()) {
    validationErrors.push("Database ID is required for Create Page.");
  }
  if (operation === "update_page" && !pageId.trim()) {
    validationErrors.push("Page ID is required for Update Page.");
  }
  validationErrors.push(...validateColumnTemplates(title, catalog));
  validationErrors.push(...validateColumnTemplates(content, catalog));

  return (
    <div className="space-y-3 rounded-md border bg-muted/20 p-3 text-xs">
      <div className="flex items-center gap-1.5 font-medium text-neutral-700 dark:text-neutral-200">
        <NotebookText className="h-4 w-4" />
        Notion Configuration
      </div>

      <div className="space-y-1">
        <label className="block font-medium text-[11px]">
          Notion Connection <span className="text-destructive">*</span>
        </label>
        {loadingAccounts ? (
          <div className="flex items-center gap-1.5 text-muted-foreground">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            Loading Notion connections...
          </div>
        ) : accountsError ? (
          <p className="text-destructive">{accountsError}</p>
        ) : accounts.length === 0 ? (
          <div className="rounded border border-amber-500/40 bg-amber-500/10 p-2 text-amber-800 dark:text-amber-300">
            No Notion token connected.{" "}
            <Link href="/integrations" className="underline font-medium">
              Connect Notion in Integrations
            </Link>
          </div>
        ) : (
          <select
            className="w-full rounded border border-input bg-background px-2 py-1.5"
            value={integrationId ?? ""}
            onChange={(e) => {
              setDatabases([]);
              setPages([]);
              patch({ integration_id: Number(e.target.value) || undefined });
            }}
          >
            <option value="">Select Notion connection...</option>
            {accounts.map((acc) => (
              <option key={acc.id} value={acc.id}>
                {acc.display_name} ({acc.status})
              </option>
            ))}
          </select>
        )}
      </div>

      <div className="space-y-1">
        <label className="block font-medium text-[11px]">Operation</label>
        <select
          className="w-full rounded border border-input bg-background px-2 py-1.5"
          value={operation}
          onChange={(e) => patch({ operation: e.target.value })}
        >
          <option value="create_page">Create Page in Database</option>
          <option value="update_page">Update Existing Page</option>
        </select>
      </div>

      {operation === "create_page" ? (
        <div className="space-y-1.5">
          <div className="flex items-center justify-between">
            <label className="font-medium text-[11px]">
              Database <span className="text-destructive">*</span>
            </label>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-6 px-1.5 text-[10px]"
              disabled={!integrationId || loadingRes}
              onClick={() => void loadResources("databases")}
            >
              <RefreshCw
                className={`mr-1 h-3 w-3 ${loadingRes ? "animate-spin" : ""}`}
              />
              Load Databases
            </Button>
          </div>
          {databases.length > 0 ? (
            <select
              className="w-full rounded border border-input bg-background px-2 py-1.5"
              value={databaseId}
              onChange={(e) => patch({ database_id: e.target.value })}
            >
              <option value="">Select database...</option>
              {databases.map((db) => (
                <option key={db.id} value={db.id}>
                  {db.name}
                </option>
              ))}
            </select>
          ) : (
            <input
              type="text"
              className="w-full rounded border border-input bg-background px-2 py-1.5 font-mono text-[11px]"
              value={databaseId}
              placeholder="Notion database ID"
              onChange={(e) => patch({ database_id: e.target.value })}
            />
          )}
        </div>
      ) : (
        <div className="space-y-1.5">
          <div className="flex items-center justify-between">
            <label className="font-medium text-[11px]">
              Target Page <span className="text-destructive">*</span>
            </label>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-6 px-1.5 text-[10px]"
              disabled={!integrationId || loadingRes}
              onClick={() => void loadResources("pages")}
            >
              <RefreshCw
                className={`mr-1 h-3 w-3 ${loadingRes ? "animate-spin" : ""}`}
              />
              Load Pages
            </Button>
          </div>
          {pages.length > 0 ? (
            <select
              className="w-full rounded border border-input bg-background px-2 py-1.5"
              value={pageId}
              onChange={(e) => patch({ page_id: e.target.value })}
            >
              <option value="">Select page...</option>
              {pages.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          ) : (
            <input
              type="text"
              className="w-full rounded border border-input bg-background px-2 py-1.5 font-mono text-[11px]"
              value={pageId}
              placeholder="Notion page ID"
              onChange={(e) => patch({ page_id: e.target.value })}
            />
          )}
        </div>
      )}

      {resError && <p className="text-[10px] text-destructive">{resError}</p>}

      <VariableInputField
        label="Page Title"
        value={title}
        onChange={(v) => patch({ title: v })}
        placeholder="Change on {{site.url}}"
        catalog={catalog}
        previewContext={activePreviewContext}
        loadingCatalog={loadingCatalog}
      />

      {operation === "create_page" && (
        <VariableInputField
          label="Body Content (optional)"
          multiline
          rows={3}
          value={content}
          onChange={(v) => patch({ content: v })}
          placeholder="{{analysis.summary}}"
          catalog={catalog}
          previewContext={activePreviewContext}
          loadingCatalog={loadingCatalog}
        />
      )}

      <div className="space-y-1">
        <label className="block font-medium text-[11px]">
          Additional Properties (JSON, optional)
        </label>
        <textarea
          rows={3}
          className="w-full rounded border border-input bg-background p-2 font-mono text-[11px]"
          placeholder='{"Severity": "{{analysis.severity}}"}'
          value={propsJson}
          onChange={(e) => {
            try {
              const parsed = e.target.value.trim()
                ? JSON.parse(e.target.value)
                : {};
              patch({ properties: parsed });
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
