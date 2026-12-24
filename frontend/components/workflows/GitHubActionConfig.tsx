"use client";

import { useState } from "react";
import Link from "next/link";
import { AlertCircle, GitBranch, Loader2, RefreshCw } from "lucide-react";
import { api } from "@/lib/api";
import type { WorkflowDefinitionJson } from "@/lib/types";
import { validateColumnTemplates } from "@/lib/workflowVariables";
import { Button } from "@/components/ui/button";
import { VariableInputField } from "./VariableInputField";
import { useWorkflowVariableCatalog } from "./useWorkflowVariableCatalog";

interface GitHubActionConfigProps {
  payload: Record<string, unknown>;
  onChange: (nextPayload: Record<string, unknown>) => void;
  workflowId?: number;
  definition?: WorkflowDefinitionJson;
  currentNodeId?: string;
}

export function GitHubActionConfig({
  payload,
  onChange,
  workflowId,
  definition,
  currentNodeId,
}: GitHubActionConfigProps) {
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
    "github",
  );

  const [repos, setRepos] = useState<{ id: string; name: string }[]>([]);
  const [issues, setIssues] = useState<{ id: string; name: string }[]>([]);
  const [loadingRes, setLoadingRes] = useState(false);
  const [resError, setResError] = useState<string | null>(null);

  const integrationId =
    typeof payload.integration_id === "number"
      ? payload.integration_id
      : undefined;
  const operation =
    typeof payload.operation === "string" ? payload.operation : "create_issue";
  const repo = typeof payload.repo === "string" ? payload.repo : "";
  const issueNumber =
    payload.issue_number !== undefined && payload.issue_number !== null
      ? String(payload.issue_number)
      : "";
  const title = typeof payload.title === "string" ? payload.title : "";
  const body = typeof payload.body === "string" ? payload.body : "";
  const labelsText = Array.isArray(payload.labels)
    ? payload.labels.join(", ")
    : "";

  const patch = (next: Record<string, unknown>) =>
    onChange({ ...payload, ...next });

  const loadRepos = async () => {
    if (!integrationId) return;
    setLoadingRes(true);
    setResError(null);
    try {
      const res = await api.listIntegrationResources<{ id: string; name: string }>(
        integrationId,
        { resource_type: "repositories" },
      );
      setRepos(res.items);
    } catch (err) {
      setResError(
        err instanceof Error ? err.message : "Failed to load repositories",
      );
    } finally {
      setLoadingRes(false);
    }
  };

  const loadIssues = async () => {
    if (!integrationId || !repo.trim()) return;
    setLoadingRes(true);
    setResError(null);
    try {
      const res = await api.listIntegrationResources<{ id: string; name: string }>(
        integrationId,
        { resource_type: "issues", parent_id: repo.trim() },
      );
      setIssues(res.items);
    } catch (err) {
      setResError(err instanceof Error ? err.message : "Failed to load issues");
    } finally {
      setLoadingRes(false);
    }
  };

  const validationErrors: string[] = [];
  if (!integrationId) validationErrors.push("Select a connected GitHub account.");
  if (!repo.trim() || !repo.includes("/")) {
    validationErrors.push("Repository in 'owner/repo' format is required.");
  }
  if (operation === "add_comment" && !issueNumber.trim()) {
    validationErrors.push("Issue number is required for Add Comment.");
  }
  if (operation === "add_comment" && !body.trim()) {
    validationErrors.push("Comment body is required.");
  }
  validationErrors.push(...validateColumnTemplates(title, catalog));
  validationErrors.push(...validateColumnTemplates(body, catalog));

  return (
    <div className="space-y-3 rounded-md border bg-muted/20 p-3 text-xs">
      <div className="flex items-center gap-1.5 font-medium text-indigo-700 dark:text-indigo-300">
        <GitBranch className="h-4 w-4" />
        GitHub Configuration
      </div>

      <div className="space-y-1">
        <label className="block font-medium text-[11px]">
          GitHub Account <span className="text-destructive">*</span>
        </label>
        {loadingAccounts ? (
          <div className="flex items-center gap-1.5 text-muted-foreground">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            Loading GitHub connections...
          </div>
        ) : accountsError ? (
          <p className="text-destructive">{accountsError}</p>
        ) : accounts.length === 0 ? (
          <div className="rounded border border-amber-500/40 bg-amber-500/10 p-2 text-amber-800 dark:text-amber-300">
            No GitHub token connected.{" "}
            <Link href="/integrations" className="underline font-medium">
              Connect GitHub in Integrations
            </Link>
          </div>
        ) : (
          <select
            className="w-full rounded border border-input bg-background px-2 py-1.5"
            value={integrationId ?? ""}
            onChange={(e) => {
              setRepos([]);
              setIssues([]);
              patch({ integration_id: Number(e.target.value) || undefined });
            }}
          >
            <option value="">Select GitHub connection...</option>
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
          <option value="create_issue">Create Issue</option>
          <option value="add_comment">Add Issue Comment</option>
        </select>
      </div>

      <div className="space-y-1.5">
        <div className="flex items-center justify-between">
          <label className="font-medium text-[11px]">
            Repository <span className="text-destructive">*</span>
          </label>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="h-6 px-1.5 text-[10px]"
            disabled={!integrationId || loadingRes}
            onClick={() => void loadRepos()}
          >
            <RefreshCw
              className={`mr-1 h-3 w-3 ${loadingRes ? "animate-spin" : ""}`}
            />
            Load Repos
          </Button>
        </div>
        {repos.length > 0 ? (
          <select
            className="w-full rounded border border-input bg-background px-2 py-1.5"
            value={repo}
            onChange={(e) => {
              setIssues([]);
              patch({ repo: e.target.value });
            }}
          >
            <option value="">Select repository...</option>
            {repos.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
          </select>
        ) : (
          <input
            type="text"
            className="w-full rounded border border-input bg-background px-2 py-1.5 font-mono text-[11px]"
            value={repo}
            placeholder="owner/repository"
            onChange={(e) => patch({ repo: e.target.value })}
          />
        )}
      </div>

      {operation === "add_comment" && (
        <div className="space-y-1.5">
          <div className="flex items-center justify-between">
            <label className="font-medium text-[11px]">
              Issue <span className="text-destructive">*</span>
            </label>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-6 px-1.5 text-[10px]"
              disabled={!integrationId || !repo.includes("/") || loadingRes}
              onClick={() => void loadIssues()}
            >
              <RefreshCw
                className={`mr-1 h-3 w-3 ${loadingRes ? "animate-spin" : ""}`}
              />
              Load Issues
            </Button>
          </div>
          {issues.length > 0 ? (
            <select
              className="w-full rounded border border-input bg-background px-2 py-1.5"
              value={issueNumber}
              onChange={(e) => patch({ issue_number: e.target.value })}
            >
              <option value="">Select issue...</option>
              {issues.map((iss) => (
                <option key={iss.id} value={iss.id}>
                  {iss.name}
                </option>
              ))}
            </select>
          ) : (
            <input
              type="text"
              className="w-full rounded border border-input bg-background px-2 py-1.5 font-mono text-[11px]"
              value={issueNumber}
              placeholder="Issue number (e.g. 42)"
              onChange={(e) => patch({ issue_number: e.target.value })}
            />
          )}
        </div>
      )}

      {resError && <p className="text-[10px] text-destructive">{resError}</p>}

      {operation === "create_issue" && (
        <>
          <VariableInputField
            label="Issue Title"
            value={title}
            onChange={(v) => patch({ title: v })}
            placeholder="[Price Change] {{site.url}}"
            catalog={catalog}
            previewContext={activePreviewContext}
            loadingCatalog={loadingCatalog}
          />
          <div className="space-y-1">
            <label className="block font-medium text-[11px]">
              Labels (comma-separated, optional)
            </label>
            <input
              type="text"
              className="w-full rounded border border-input bg-background px-2 py-1.5 text-[11px]"
              value={labelsText}
              placeholder="monitoring, price-alert"
              onChange={(e) =>
                patch({
                  labels: e.target.value
                    .split(",")
                    .map((s) => s.trim())
                    .filter(Boolean),
                })
              }
            />
          </div>
        </>
      )}

      <VariableInputField
        label={operation === "add_comment" ? "Comment Body" : "Issue Body"}
        required={operation === "add_comment"}
        multiline
        rows={4}
        value={body}
        onChange={(v) => patch({ body: v })}
        placeholder="Detected change: {{analysis.summary}}"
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
