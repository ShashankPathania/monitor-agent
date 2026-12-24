"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  AlertCircle,
  CheckCircle2,
  Eye,
  FileSpreadsheet,
  FolderSearch,
  Loader2,
  Plus,
  Trash2,
} from "lucide-react";
import { api } from "@/lib/api";
import type {
  UserIntegration,
  WorkflowDefinitionJson,
  WorkflowVariableCatalog,
  WorkflowVariableItem,
} from "@/lib/types";
import {
  insertVariableToken,
  previewColumnValue,
  validateColumnTemplates,
} from "@/lib/workflowVariables";
import { Button } from "@/components/ui/button";
import { GoogleSheetsBrowserDialog } from "@/components/integrations/GoogleSheetsBrowserDialog";
import { VariablePickerPopover } from "@/components/workflows/VariablePickerPopover";

interface GoogleSheetsActionConfigProps {
  payload: Record<string, unknown>;
  onChange: (nextPayload: Record<string, unknown>) => void;
  workflowId?: number;
  definition?: WorkflowDefinitionJson;
  currentNodeId?: string;
  onApplyTargetToAllSheetsNodes?: (target: {
    integration_id: number;
    spreadsheet_id: string;
    spreadsheet_name: string;
    worksheet_name: string;
  }) => void;
}

export function GoogleSheetsActionConfig({
  payload,
  onChange,
  workflowId,
  definition,
  currentNodeId,
  onApplyTargetToAllSheetsNodes,
}: GoogleSheetsActionConfigProps) {
  const [accounts, setAccounts] = useState<UserIntegration[]>([]);
  const [loadingAccounts, setLoadingAccounts] = useState(true);
  const [accountsError, setAccountsError] = useState<string | null>(null);
  const [browserOpen, setBrowserOpen] = useState(false);

  const [catalog, setCatalog] = useState<WorkflowVariableCatalog | null>(null);
  const [loadingCatalog, setLoadingCatalog] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [showPreview, setShowPreview] = useState(true);
  const [previewSource, setPreviewSource] = useState<"sample" | "latest_run">("sample");

  const inputRefs = useRef<Record<number, HTMLInputElement | null>>({});

  useEffect(() => {
    let active = true;
    setLoadingAccounts(true);
    api
      .listUserIntegrations()
      .then((list) => {
        if (!active) return;
        setAccounts(list.filter((c) => c.provider === "google_sheets"));
      })
      .catch((err) => {
        if (!active) return;
        setAccountsError(
          err instanceof Error ? err.message : "Failed to load Google accounts",
        );
      })
      .finally(() => {
        if (active) setLoadingAccounts(false);
      });
    return () => {
      active = false;
    };
  }, []);

  // Re-fetch authoritative variable catalog from backend when graph/node changes.
  const definitionSignature = useMemo(() => {
    if (!definition) return "";
    return JSON.stringify({
      trigger: definition.trigger,
      nodes: definition.nodes.map((n) => ({
        id: n.id,
        type: n.type,
        operation: n.operation,
        output_schema: n.output_schema,
        mappings: n.mappings,
        handler: n.handler,
      })),
      edges: definition.edges,
    });
  }, [definition]);

  useEffect(() => {
    let active = true;
    setLoadingCatalog(true);
    setCatalogError(null);
    const req = workflowId
      ? api.getWorkflowVariables(workflowId, {
          definition,
          target_node_id: currentNodeId ?? null,
        })
      : api.getDraftWorkflowVariables({
          definition,
          target_node_id: currentNodeId ?? null,
          site_id: definition?.trigger?.site_id ?? null,
        });
    req
      .then((data) => {
        if (!active) return;
        setCatalog(data);
        if (!data.latest_run_context && previewSource === "latest_run") {
          setPreviewSource("sample");
        }
      })
      .catch((err) => {
        if (!active) return;
        setCatalog(null);
        setCatalogError(
          err instanceof Error ? err.message : "Failed to load workflow variables",
        );
      })
      .finally(() => {
        if (active) setLoadingCatalog(false);
      });
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workflowId, currentNodeId, definitionSignature]);

  const integrationId =
    typeof payload.integration_id === "number" ? payload.integration_id : undefined;
  const operation =
    typeof payload.operation === "string" ? payload.operation : "append_rows";
  const spreadsheetId =
    typeof payload.spreadsheet_id === "string" ? payload.spreadsheet_id : "";
  const spreadsheetName =
    typeof payload.spreadsheet_name === "string" ? payload.spreadsheet_name : "";
  const worksheetName =
    typeof payload.worksheet_name === "string" ? payload.worksheet_name : "";
  const cellRange = typeof payload.range === "string" ? payload.range : "";

  // Normalize values into a single editable row of string columns for the UI
  const rawValues = Array.isArray(payload.values) ? payload.values : [];
  const firstRow: string[] = Array.isArray(rawValues[0])
    ? rawValues[0].map((v) => String(v ?? ""))
    : rawValues.length > 0
      ? rawValues.map((v) => String(v ?? ""))
      : ["{{site.url}}", "{{analysis.summary}}"];

  const selectedAccount = accounts.find((a) => a.id === integrationId) ?? null;

  const activePreviewContext = useMemo(() => {
    if (!catalog) return null;
    if (previewSource === "latest_run" && catalog.latest_run_context) {
      return catalog.latest_run_context;
    }
    return catalog.sample_context;
  }, [catalog, previewSource]);

  const sheetNodeCount = useMemo(
    () =>
      (definition?.nodes ?? []).filter(
        (n) => n.type === "action" && n.handler === "google_sheets",
      ).length,
    [definition],
  );

  const updateField = (patch: Record<string, unknown>) => {
    onChange({
      ...payload,
      ...patch,
    });
  };

  const updateRowColumns = (cols: string[], nextOp = operation) => {
    updateField({
      operation: nextOp,
      values: [cols],
    });
  };

  const handleInsertVariable = (idx: number, item: WorkflowVariableItem) => {
    const input = inputRefs.current[idx];
    const current = firstRow[idx] ?? "";
    const nextValue = insertVariableToken(
      current,
      item.token,
      input?.selectionStart,
      input?.selectionEnd,
    );
    const next = [...firstRow];
    next[idx] = nextValue;
    updateRowColumns(next);
  };

  const columnChecks = useMemo(
    () =>
      firstRow.map((col) => {
        const errors = validateColumnTemplates(col, catalog);
        const preview = previewColumnValue(col, activePreviewContext, catalog);
        return { errors, preview };
      }),
    [firstRow, catalog, activePreviewContext],
  );

  const validationErrors: string[] = [];
  if (!integrationId) validationErrors.push("Select a connected Google account.");
  if (!spreadsheetId) validationErrors.push("Select a target spreadsheet.");
  if (!worksheetName) validationErrors.push("Select a target worksheet.");
  if (operation === "update_range" && !cellRange.trim()) {
    validationErrors.push("Specify an A1 range for Update Range.");
  }
  if (firstRow.length === 0) {
    validationErrors.push("Add at least one column value.");
  }
  columnChecks.forEach((chk, idx) => {
    chk.errors.forEach((err) => {
      validationErrors.push(`Column ${idx + 1}: ${err}`);
    });
  });

  return (
    <div className="space-y-3 rounded-md border bg-muted/20 p-3 text-xs">
      <div className="flex items-center gap-1.5 font-medium text-emerald-700 dark:text-emerald-300">
        <FileSpreadsheet className="h-4 w-4" />
        Google Sheets Configuration
      </div>

      {/* 1. Connected Google Account */}
      <div className="space-y-1">
        <label className="block font-medium">Google Account</label>
        {loadingAccounts ? (
          <div className="flex items-center gap-1.5 text-muted-foreground">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            Loading connected accounts...
          </div>
        ) : accountsError ? (
          <p className="text-destructive">{accountsError}</p>
        ) : accounts.length === 0 ? (
          <div className="rounded border border-amber-500/40 bg-amber-500/10 p-2 text-amber-800 dark:text-amber-300">
            No Google account connected.{" "}
            <Link href="/integrations" className="underline font-medium">
              Connect Google in Integrations
            </Link>
          </div>
        ) : (
          <select
            className="w-full rounded border border-input bg-background px-2 py-1.5"
            value={integrationId ?? ""}
            onChange={(e) => {
              const val = Number(e.target.value);
              updateField({
                integration_id: val || undefined,
                spreadsheet_id: "",
                spreadsheet_name: "",
                worksheet_name: "",
              });
            }}
          >
            <option value="">Select Google account...</option>
            {accounts.map((acc) => (
              <option key={acc.id} value={acc.id}>
                {acc.display_name} ({acc.status})
              </option>
            ))}
          </select>
        )}
      </div>

      {/* 2. Spreadsheet & Worksheet */}
      <div className="space-y-1.5">
        <label className="block font-medium">Spreadsheet & Worksheet</label>
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="w-full"
          disabled={!selectedAccount || selectedAccount.status !== "connected"}
          onClick={() => setBrowserOpen(true)}
        >
          <FolderSearch className="mr-1.5 h-3.5 w-3.5" />
          Browse Spreadsheets & Worksheets
        </Button>
        {spreadsheetId && worksheetName && (
          <div className="rounded border bg-background px-2.5 py-1.5 text-[11px] space-y-1">
            <div>
              <span className="text-muted-foreground">Spreadsheet: </span>
              <span className="font-medium">{spreadsheetName || spreadsheetId}</span>
            </div>
            <div>
              <span className="text-muted-foreground">Worksheet: </span>
              <span className="font-medium">{worksheetName}</span>
            </div>
            {sheetNodeCount > 1 &&
              integrationId &&
              onApplyTargetToAllSheetsNodes && (
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  className="mt-1 h-6 w-full text-[10px]"
                  onClick={() =>
                    onApplyTargetToAllSheetsNodes({
                      integration_id: integrationId,
                      spreadsheet_id: spreadsheetId,
                      spreadsheet_name: spreadsheetName,
                      worksheet_name: worksheetName,
                    })
                  }
                >
                  Apply Sheet to All {sheetNodeCount} Google Sheets Nodes
                </Button>
              )}
          </div>
        )}
      </div>

      {/* 3. Operation */}
      <div className="space-y-1">
        <label className="block font-medium">Operation</label>
        <select
          className="w-full rounded border border-input bg-background px-2 py-1.5"
          value={operation}
          onChange={(e) => {
            const nextOp = e.target.value;
            updateField({
              operation: nextOp,
              values: [firstRow],
            });
          }}
        >
          <option value="append_rows">Append Rows</option>
          <option value="update_range">Update Range</option>
          <option value="create_header">Create Header</option>
        </select>
      </div>

      {operation === "update_range" && (
        <div className="space-y-1">
          <label className="block font-medium">A1 Range</label>
          <input
            type="text"
            className="w-full rounded border border-input bg-background px-2 py-1.5"
            placeholder="e.g. A2:D2"
            value={cellRange}
            onChange={(e) => updateField({ range: e.target.value })}
          />
        </div>
      )}

      {/* 4. Row Values / Visual Variable Mapping */}
      <div className="space-y-2">
        <div className="flex items-center justify-between gap-1">
          <label className="font-medium">
            {operation === "create_header" ? "Header Columns" : "Row Values (Column Mapping)"}
          </label>
          <div className="flex items-center gap-1">
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-6 px-1.5 text-[11px]"
              onClick={() => setShowPreview((p) => !p)}
              title="Toggle resolved value preview"
            >
              <Eye className="mr-1 h-3 w-3" />
              {showPreview ? "Hide Preview" : "Preview"}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-6 px-1.5 text-[11px]"
              onClick={() => updateRowColumns([...firstRow, ""])}
            >
              <Plus className="mr-1 h-3 w-3" />
              Add Column
            </Button>
          </div>
        </div>

        {showPreview && catalog?.latest_run_context && (
          <div className="flex items-center justify-between rounded border bg-background px-2 py-1 text-[10px]">
            <span className="text-muted-foreground">Preview source:</span>
            <select
              className="rounded border border-input bg-background px-1.5 py-0.5 text-[10px]"
              value={previewSource}
              onChange={(e) =>
                setPreviewSource(e.target.value as "sample" | "latest_run")
              }
            >
              <option value="sample">Sample Execution Context</option>
              <option value="latest_run">
                Latest Run ({catalog.latest_run_id})
              </option>
            </select>
          </div>
        )}

        {catalogError && (
          <p className="text-[11px] text-amber-700 dark:text-amber-400">
            Could not refresh variable catalog: {catalogError}
          </p>
        )}

        <div className="space-y-2">
          {firstRow.map((col, idx) => {
            const check = columnChecks[idx];
            const hasColError = check.errors.length > 0;
            const hasTemplateToken = /\{\{/.test(col);

            return (
              <div
                key={idx}
                className={`rounded border bg-background p-1.5 space-y-1 ${
                  hasColError ? "border-destructive/60" : "border-border"
                }`}
              >
                <div className="flex items-center justify-between text-[10px] text-muted-foreground">
                  <span>Column {idx + 1}</span>
                  {hasTemplateToken && !hasColError && check.preview.ok && (
                    <span className="inline-flex items-center gap-0.5 text-emerald-700 dark:text-emerald-400">
                      <CheckCircle2 className="h-2.5 w-2.5" />
                      Valid expression
                    </span>
                  )}
                </div>

                <div className="flex items-center gap-1">
                  <input
                    ref={(el) => {
                      inputRefs.current[idx] = el;
                    }}
                    type="text"
                    className="flex-1 min-w-0 rounded border border-input bg-background px-2 py-1 font-mono text-[11px]"
                    value={col}
                    placeholder={`Static text or {{variable}}`}
                    onChange={(e) => {
                      const next = [...firstRow];
                      next[idx] = e.target.value;
                      updateRowColumns(next);
                    }}
                  />
                  <VariablePickerPopover
                    catalog={catalog}
                    previewContext={activePreviewContext}
                    loading={loadingCatalog}
                    onSelect={(item) => handleInsertVariable(idx, item)}
                  />
                  {firstRow.length > 1 && (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-7 w-7 p-0 text-destructive shrink-0"
                      onClick={() => updateRowColumns(firstRow.filter((_, i) => i !== idx))}
                      title="Remove column"
                    >
                      <Trash2 className="h-3 w-3" />
                    </Button>
                  )}
                </div>

                {hasColError && (
                  <div className="text-[10px] text-destructive space-y-0.5">
                    {check.errors.map((err) => (
                      <div key={err}>• {err}</div>
                    ))}
                  </div>
                )}

                {showPreview && col && (
                  <div className="rounded bg-muted/60 px-1.5 py-1 text-[10px]">
                    <span className="text-muted-foreground">Preview: </span>
                    <span
                      className={
                        check.preview.unavailable
                          ? "text-muted-foreground italic break-all"
                          : check.preview.ok
                            ? "text-foreground break-all"
                            : "text-amber-700 dark:text-amber-400 break-all"
                      }
                    >
                      {check.preview.previewText}
                    </span>
                  </div>
                )}
              </div>
            );
          })}
        </div>

        <p className="text-[10px] text-muted-foreground">
          Use the <strong>Variables</strong> picker to insert backend-verified fields
          or enter static text / custom <code className="font-mono">{"{{path}}"}</code> expressions.
          Unresolved variables fail execution rather than sending blank strings.
        </p>
      </div>

      {validationErrors.length > 0 && (
        <div className="rounded border border-destructive/40 bg-destructive/10 p-2 text-[11px] text-destructive space-y-0.5">
          <div className="flex items-center gap-1 font-medium">
            <AlertCircle className="h-3.5 w-3.5" />
            Configuration incomplete
          </div>
          {validationErrors.map((err) => (
            <div key={err}>• {err}</div>
          ))}
        </div>
      )}

      {browserOpen && selectedAccount && (
        <GoogleSheetsBrowserDialog
          integration={selectedAccount}
          onClose={() => setBrowserOpen(false)}
          onSelect={({ spreadsheetId: sid, spreadsheetName: sname, worksheetName: wname }) => {
            updateField({
              spreadsheet_id: sid,
              spreadsheet_name: sname,
              worksheet_name: wname,
              operation,
              values: payload.values ?? [firstRow],
            });
          }}
        />
      )}
    </div>
  );
}
