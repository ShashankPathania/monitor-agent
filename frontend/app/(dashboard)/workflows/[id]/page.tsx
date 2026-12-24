"use client";

import { useEffect, useMemo, useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import { ArrowLeft, Play, Plus, RefreshCw, Save, Sparkles, UploadCloud, Trash2 } from "lucide-react";
import { api } from "@/lib/api";
import type {
  Workflow,
  WorkflowDefinitionJson,
  WorkflowEdgeJson,
  WorkflowNodeJson,
  WorkflowNodeType,
  WorkflowRun,
  WorkflowTemplate,
  WorkflowVersion,
} from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { GoogleSheetsActionConfig } from "@/components/workflows/GoogleSheetsActionConfig";
import { EmailActionConfig } from "@/components/workflows/EmailActionConfig";
import { SlackActionConfig } from "@/components/workflows/SlackActionConfig";
import { NotionActionConfig } from "@/components/workflows/NotionActionConfig";
import { GitHubActionConfig } from "@/components/workflows/GitHubActionConfig";
import { N8NActionConfig } from "@/components/workflows/N8NActionConfig";
import { WebhookActionConfig } from "@/components/workflows/WebhookActionConfig";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

const NODE_PALETTE: { type: WorkflowNodeType; label: string; color: string }[] = [
  { type: "condition", label: "Condition", color: "border-amber-500/50 bg-amber-500/5" },
  { type: "transform", label: "Transform", color: "border-sky-500/50 bg-sky-500/5" },
  { type: "ai_operation", label: "AI Operation", color: "border-purple-500/50 bg-purple-500/5" },
  { type: "action", label: "Action", color: "border-emerald-500/50 bg-emerald-500/5" },
  { type: "approval", label: "Approval", color: "border-rose-500/50 bg-rose-500/5" },
  { type: "wait", label: "Wait", color: "border-slate-500/50 bg-slate-500/5" },
];

function defaultNode(type: WorkflowNodeType, index: number): WorkflowNodeJson {
  const id = `${type}_${index}`;
  switch (type) {
    case "condition":
      return {
        id,
        type,
        expression: { field: "analysis.change_score", op: "gt", value: 5 },
      };
    case "transform":
      return { id, type, mappings: { summary: "analysis.summary" } };
    case "ai_operation":
      return {
        id,
        type,
        operation: "summarize",
        prompt_template: "Summarize: {{analysis.summary}}",
      };
    case "action":
      return {
        id,
        type,
        handler: "slack",
        payload_template: { message: "Change detected" },
      };
    case "approval":
      return { id, type, policy: "high_risk", action_node_id: "" };
    case "wait":
      return { id, type, delay_seconds: 60 };
  }
}

function computeNodePositions(
  def: WorkflowDefinitionJson,
): Record<string, { x: number; y: number }> {
  const inDegree: Record<string, number> = {};
  const outgoing: Record<string, string[]> = {};
  for (const n of def.nodes) {
    inDegree[n.id] = 0;
    outgoing[n.id] = [];
  }
  for (const e of def.edges) {
    if (e.from in outgoing && e.to in inDegree) {
      outgoing[e.from].push(e.to);
      inDegree[e.to] += 1;
    }
  }
  const layer: Record<string, number> = {};
  const queue = def.nodes.filter((n) => inDegree[n.id] === 0).map((n) => n.id);
  queue.forEach((id) => {
    layer[id] = 0;
  });
  let head = 0;
  while (head < queue.length) {
    const cur = queue[head++];
    for (const nxt of outgoing[cur] ?? []) {
      layer[nxt] = Math.max(layer[nxt] ?? 0, (layer[cur] ?? 0) + 1);
      inDegree[nxt] -= 1;
      if (inDegree[nxt] <= 0) {
        queue.push(nxt);
      }
    }
  }
  const byLayer: Record<number, string[]> = {};
  def.nodes.forEach((n, idx) => {
    const col = layer[n.id] ?? idx;
    byLayer[col] = byLayer[col] ?? [];
    byLayer[col].push(n.id);
  });

  const result: Record<string, { x: number; y: number }> = {};
  Object.entries(byLayer).forEach(([colStr, ids]) => {
    const col = Number(colStr);
    ids.forEach((id, rowIdx) => {
      result[id] = { x: 36 + col * 225, y: 40 + rowIdx * 115 };
    });
  });
  return result;
}

const SAMPLE_RUN_PRESETS = {
  high: {
    analysis: {
      change_type: "price_drop",
      severity: "high",
      change_score: 22.5,
      has_change: true,
      summary: "Pro plan dropped from $99/mo to $79/mo (-20.2%)",
    },
    change_id: 101,
    detected_at: "2026-12-05T09:00:00",
  },
  low: {
    analysis: {
      change_type: "content_update",
      severity: "low",
      change_score: 2.1,
      has_change: true,
      summary: "Minor footer copyright year and wording update",
    },
    change_id: 102,
    detected_at: "2026-12-05T09:00:00",
  },
};

export default function WorkflowBuilderPage() {
  const params = useParams<{ id: string }>();
  const workflowId = Number(params.id);

  const [workflow, setWorkflow] = useState<Workflow | null>(null);
  const [versions, setVersions] = useState<WorkflowVersion[]>([]);
  const [definition, setDefinition] = useState<WorkflowDefinitionJson | null>(null);
  const [positions, setPositions] = useState<Record<string, { x: number; y: number }>>({});
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);

  const [edgeFrom, setEdgeFrom] = useState("");
  const [edgeTo, setEdgeTo] = useState("");
  const [edgeBranch, setEdgeBranch] = useState("");

  const [loading, setLoading] = useState(true);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [publishConfirmOpen, setPublishConfirmOpen] = useState(false);
  const [runConfirmOpen, setRunConfirmOpen] = useState(false);
  const [running, setRunning] = useState(false);
  const [templates, setTemplates] = useState<WorkflowTemplate[]>([]);
  const [runs, setRuns] = useState<WorkflowRun[]>([]);
  const [useSampleTestContext, setUseSampleTestContext] = useState(true);
  const [sampleContextText, setSampleContextText] = useState(
    JSON.stringify(SAMPLE_RUN_PRESETS.high, null, 2),
  );
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    async function load() {
      setLoading(true);
      setError(null);
      try {
        const [wf, vers, runList, tplList] = await Promise.all([
          api.getWorkflow(workflowId),
          api.listWorkflowVersions(workflowId),
          api.listWorkflowRuns(workflowId),
          api.listWorkflowTemplates().catch(() => [] as WorkflowTemplate[]),
        ]);
        setWorkflow(wf);
        setVersions(vers);
        setRuns(runList);
        setTemplates(tplList);
        const latest = vers[0]?.definition_json ?? {
          schema_version: "1.0" as const,
          name: wf.name,
          trigger: {
            type: wf.site_id ? ("site_change" as const) : ("manual" as const),
            site_id: wf.site_id,
          },
          nodes: [],
          edges: [],
        };
        setDefinition(latest);
        setPositions(computeNodePositions(latest));
        if (latest.nodes.length > 0) {
          setSelectedNodeId(latest.nodes[0].id);
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load workflow");
      } finally {
        setLoading(false);
      }
    }
    if (!Number.isNaN(workflowId)) load();
  }, [workflowId]);

  const selectedNode = useMemo(
    () => definition?.nodes.find((n) => n.id === selectedNodeId) ?? null,
    [definition, selectedNodeId],
  );

  function addNode(type: WorkflowNodeType) {
    if (!definition) return;
    const node = defaultNode(type, definition.nodes.length + 1);
    setDefinition({ ...definition, nodes: [...definition.nodes, node] });
    setPositions((prev) => ({
      ...prev,
      [node.id]: {
        x: 40 + (definition.nodes.length % 3) * 240,
        y: 40 + Math.floor(definition.nodes.length / 3) * 140,
      },
    }));
    setSelectedNodeId(node.id);
    setDirty(true);
  }

  function updateNode(updated: WorkflowNodeJson) {
    if (!definition) return;
    setDefinition({
      ...definition,
      nodes: definition.nodes.map((n) => (n.id === updated.id ? updated : n)),
    });
    setDirty(true);
  }

  function removeNode(id: string) {
    if (!definition) return;
    setDefinition({
      ...definition,
      nodes: definition.nodes.filter((n) => n.id !== id),
      edges: definition.edges.filter((e) => e.from !== id && e.to !== id),
    });
    if (selectedNodeId === id) setSelectedNodeId(null);
    setDirty(true);
  }

  function addEdge() {
    if (!definition || !edgeFrom || !edgeTo || edgeFrom === edgeTo) return;
    const newEdge: WorkflowEdgeJson = {
      from: edgeFrom,
      to: edgeTo,
      branch: edgeBranch.trim() || null,
    };
    setDefinition({ ...definition, edges: [...definition.edges, newEdge] });
    setEdgeBranch("");
    setDirty(true);
  }

  function removeEdge(idx: number) {
    if (!definition) return;
    setDefinition({
      ...definition,
      edges: definition.edges.filter((_, i) => i !== idx),
    });
    setDirty(true);
  }

  async function saveDraft(): Promise<WorkflowVersion | null> {
    if (!definition) return null;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const ver = await api.createWorkflowVersion(workflowId, definition);
      setVersions((prev) => [ver, ...prev]);
      setDirty(false);
      setNotice(`Saved draft version v${ver.version_number}`);
      return ver;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save version");
      return null;
    } finally {
      setSaving(false);
    }
  }

  async function confirmPublish() {
    setPublishConfirmOpen(false);
    setPublishing(true);
    setError(null);
    setNotice(null);
    try {
      let target = versions[0];
      if (dirty || !target) {
        const saved = await saveDraft();
        if (!saved) return;
        target = saved;
      }
      const published = await api.publishWorkflowVersion(workflowId, target.id);
      setVersions((prev) =>
        prev.map((v) => (v.id === published.id ? published : v)),
      );
      setWorkflow((prev) =>
        prev ? { ...prev, current_version_id: published.id } : prev,
      );
      setNotice(`Published version v${published.version_number}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Validation or publish failed");
    } finally {
      setPublishing(false);
    }
  }

  async function refreshRuns() {
    try {
      setRuns(await api.listWorkflowRuns(workflowId));
    } catch {
      // ignore refresh errors
    }
  }

  function applyGoogleSheetsTargetToAllNodes(target: {
    integration_id: number;
    spreadsheet_id: string;
    spreadsheet_name: string;
    worksheet_name: string;
  }) {
    if (!definition) return;
    setDefinition({
      ...definition,
      nodes: definition.nodes.map((n) =>
        n.type === "action" && n.handler === "google_sheets"
          ? {
              ...n,
              payload_template: {
                ...(n.payload_template ?? {}),
                integration_id: target.integration_id,
                spreadsheet_id: target.spreadsheet_id,
                spreadsheet_name: target.spreadsheet_name,
                worksheet_name: target.worksheet_name,
              },
            }
          : n,
      ),
    });
    setDirty(true);
    setNotice("Applied Google Sheet target to all Google Sheets nodes in this draft.");
  }

  function loadIntelligenceTemplate() {
    if (!workflow || templates.length === 0) return;
    const tpl = templates[0];
    const nextDef: WorkflowDefinitionJson = {
      ...tpl.definition,
      name: workflow.name || tpl.definition.name,
      trigger: {
        ...tpl.definition.trigger,
        site_id: workflow.site_id ?? tpl.definition.trigger.site_id ?? null,
      },
    };
    setDefinition(nextDef);
    setPositions(computeNodePositions(nextDef));
    setSelectedNodeId(nextDef.nodes[0]?.id ?? null);
    setDirty(true);
    setNotice(
      `Loaded "${tpl.name}" template. Select your Google Sheet on Google Sheets nodes, then Save Draft & Publish.`,
    );
  }

  async function confirmRunWorkflow() {
    if (running) return;
    let initialCtx: Record<string, unknown> = {};
    if (definition?.trigger.type === "site_change" && useSampleTestContext) {
      try {
        const parsed = JSON.parse(sampleContextText);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          initialCtx = parsed as Record<string, unknown>;
        }
      } catch {
        setError("Test context must be valid JSON before starting run.");
        return;
      }
    }
    setRunConfirmOpen(false);
    setRunning(true);
    setError(null);
    setNotice(null);
    try {
      const triggered = await api.runWorkflow(workflowId, initialCtx);
      setNotice(`Started run ${triggered.run_id} (${triggered.status})`);
      await refreshRuns();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start workflow run");
    } finally {
      setRunning(false);
    }
  }

  if (loading) {
    return <div className="p-6 text-sm text-muted-foreground">Loading builder...</div>;
  }

  if (!workflow || !definition) {
    return (
      <div className="p-6 space-y-3">
        <p className="text-sm text-destructive">{error || "Workflow not found"}</p>
        <Link href="/workflows">
          <Button variant="outline" size="sm">Back to Workflows</Button>
        </Link>
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full">
      {/* Top Toolbar */}
      <div className="flex items-center justify-between border-b border-border px-4 py-3 gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <Link href="/workflows">
            <Button variant="ghost" size="sm">
              <ArrowLeft className="h-4 w-4 mr-1" />
              Workflows
            </Button>
          </Link>
          <h1 className="font-semibold text-base truncate">{workflow.name}</h1>
          {dirty && <Badge variant="secondary">Unsaved changes</Badge>}
          {workflow.current_version_id && (
            <Badge variant="default">Published #{workflow.current_version_id}</Badge>
          )}
        </div>
        <div className="flex items-center gap-2">
          {templates.length > 0 && (
            <Button
              variant="outline"
              size="sm"
              onClick={loadIntelligenceTemplate}
              title="Load Website Change Intelligence Pipeline template into draft"
            >
              <Sparkles className="h-3.5 w-3.5 mr-1.5 text-purple-600 dark:text-purple-400" />
              Load Template
            </Button>
          )}
          <Button variant="outline" size="sm" onClick={saveDraft} disabled={saving}>
            <Save className="h-3.5 w-3.5 mr-1.5" />
            {saving ? "Saving..." : "Save Draft"}
          </Button>
          <Button
            size="sm"
            onClick={() => setPublishConfirmOpen(true)}
            disabled={publishing}
          >
            <UploadCloud className="h-3.5 w-3.5 mr-1.5" />
            {publishing ? "Publishing..." : "Publish"}
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => setRunConfirmOpen(true)}
            disabled={running || !workflow.current_version_id}
          >
            <Play className="h-3.5 w-3.5 mr-1.5" />
            {running ? "Starting..." : "Run"}
          </Button>
        </div>
      </div>

      {error && (
        <div className="mx-4 mt-3 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {error}
        </div>
      )}
      {notice && (
        <div className="mx-4 mt-3 rounded-md border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300">
          {notice}
        </div>
      )}

      {/* Main 3-column Builder */}
      <div className="flex-1 grid grid-cols-12 min-h-0">
        {/* Node Palette & Edges */}
        <div className="col-span-3 border-r border-border p-3 space-y-4 overflow-y-auto">
          <div className="space-y-2">
            <p className="text-xs font-semibold uppercase text-muted-foreground">
              Add Node
            </p>
            <div className="grid grid-cols-1 gap-1.5">
              {NODE_PALETTE.map((item) => (
                <Button
                  key={item.type}
                  variant="outline"
                  size="sm"
                  className="justify-start"
                  onClick={() => addNode(item.type)}
                >
                  <Plus className="h-3.5 w-3.5 mr-1.5" />
                  {item.label}
                </Button>
              ))}
            </div>
          </div>

          <div className="space-y-2 pt-3 border-t border-border">
            <p className="text-xs font-semibold uppercase text-muted-foreground">
              Connect Nodes
            </p>
            <select
              className="w-full rounded border border-input bg-background px-2 py-1.5 text-xs"
              value={edgeFrom}
              onChange={(e) => setEdgeFrom(e.target.value)}
            >
              <option value="">From node...</option>
              {definition.nodes.map((n) => (
                <option key={n.id} value={n.id}>{n.id}</option>
              ))}
            </select>
            <select
              className="w-full rounded border border-input bg-background px-2 py-1.5 text-xs"
              value={edgeTo}
              onChange={(e) => setEdgeTo(e.target.value)}
            >
              <option value="">To node...</option>
              {definition.nodes.map((n) => (
                <option key={n.id} value={n.id}>{n.id}</option>
              ))}
            </select>
            <input
              className="w-full rounded border border-input bg-background px-2 py-1.5 text-xs"
              placeholder="Branch (optional: true, false, approved)"
              value={edgeBranch}
              onChange={(e) => setEdgeBranch(e.target.value)}
            />
            <Button size="sm" variant="secondary" className="w-full" onClick={addEdge}>
              Add Edge
            </Button>

            <div className="space-y-1 pt-2">
              {definition.edges.map((e, i) => (
                <div
                  key={`${e.from}-${e.to}-${i}`}
                  className="flex items-center justify-between text-xs rounded border border-border px-2 py-1"
                >
                  <span className="truncate">
                    {e.from} → {e.to} {e.branch ? `(${e.branch})` : ""}
                  </span>
                  <button onClick={() => removeEdge(i)} title="Remove edge">
                    <Trash2 className="h-3 w-3 text-destructive" />
                  </button>
                </div>
              ))}
            </div>
          </div>
        </div>

        {/* Canvas */}
        <div className="col-span-6 relative bg-muted/20 overflow-auto p-4 min-h-[420px]">
          <svg className="absolute inset-0 w-full h-full pointer-events-none">
            {definition.edges.map((e, idx) => {
              const p1 = positions[e.from] ?? { x: 40, y: 40 };
              const p2 = positions[e.to] ?? { x: 240, y: 40 };
              const x1 = p1.x + 88;
              const y1 = p1.y + 30;
              const x2 = p2.x + 88;
              const y2 = p2.y + 30;
              const mx = (x1 + x2) / 2;
              const my = (y1 + y2) / 2;
              return (
                <g key={idx}>
                  <line
                    x1={x1}
                    y1={y1}
                    x2={x2}
                    y2={y2}
                    stroke="currentColor"
                    strokeOpacity={0.35}
                    strokeWidth={2}
                  />
                  {e.branch && (
                    <text
                      x={mx}
                      y={my - 4}
                      textAnchor="middle"
                      fontSize={10}
                      fill="currentColor"
                      opacity={0.75}
                    >
                      {e.branch}
                    </text>
                  )}
                </g>
              );
            })}
          </svg>
          {definition.nodes.length === 0 ? (
            <div className="h-full flex flex-col items-center justify-center gap-2 text-xs text-muted-foreground">
              <p>Add nodes from the palette to build your workflow graph.</p>
              {templates.length > 0 && (
                <Button size="sm" variant="outline" onClick={loadIntelligenceTemplate}>
                  <Sparkles className="h-3.5 w-3.5 mr-1.5" />
                  Load Website Change Intelligence Pipeline
                </Button>
              )}
            </div>
          ) : (
            definition.nodes.map((node) => {
              const pos = positions[node.id] ?? { x: 40, y: 40 };
              const meta = NODE_PALETTE.find((p) => p.type === node.type);
              const isSelected = node.id === selectedNodeId;
              const subtitle =
                node.type === "action"
                  ? node.handler
                  : node.type === "ai_operation"
                    ? `${node.operation}${node.output_schema ? " · structured" : ""}`
                    : node.type === "condition"
                      ? String((node.expression as Record<string, unknown> | undefined)?.field ?? "expression")
                      : null;
              return (
                <div
                  key={node.id}
                  onClick={() => setSelectedNodeId(node.id)}
                  style={{ left: pos.x, top: pos.y }}
                  className={`absolute w-44 rounded-md border p-2.5 cursor-pointer bg-background shadow-sm ${
                    meta?.color || ""
                  } ${isSelected ? "ring-2 ring-primary" : ""}`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="text-xs font-semibold truncate">{node.id}</span>
                    <Badge variant="outline" className="text-[10px] px-1 py-0">
                      {node.type}
                    </Badge>
                  </div>
                  {subtitle && (
                    <p className="mt-1 text-[10px] text-muted-foreground truncate">
                      {subtitle}
                    </p>
                  )}
                </div>
              );
            })
          )}
        </div>

        {/* Properties Panel */}
        <div className="col-span-3 border-l border-border p-3 space-y-3 overflow-y-auto">
          <p className="text-xs font-semibold uppercase text-muted-foreground">
            Properties
          </p>
          {!selectedNode ? (
            <p className="text-xs text-muted-foreground">
              Select a node on the canvas to configure it.
            </p>
          ) : (
            <div className="space-y-3 text-xs">
              <div className="flex items-center justify-between">
                <span className="font-medium">{selectedNode.id}</span>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => removeNode(selectedNode.id)}
                >
                  <Trash2 className="h-3.5 w-3.5 text-destructive" />
                </Button>
              </div>

              {selectedNode.type === "condition" && (
                <div className="space-y-1.5">
                  <label className="font-medium">Expression (JSON)</label>
                  <textarea
                    rows={5}
                    className="w-full rounded border border-input bg-background p-2 font-mono text-[11px]"
                    value={JSON.stringify(selectedNode.expression ?? {}, null, 2)}
                    onChange={(e) => {
                      try {
                        updateNode({
                          ...selectedNode,
                          expression: JSON.parse(e.target.value),
                        });
                      } catch {
                        // wait for valid JSON
                      }
                    }}
                  />
                </div>
              )}

              {selectedNode.type === "transform" && (
                <div className="space-y-1.5">
                  <label className="font-medium">Mappings (JSON)</label>
                  <textarea
                    rows={5}
                    className="w-full rounded border border-input bg-background p-2 font-mono text-[11px]"
                    value={JSON.stringify(selectedNode.mappings ?? {}, null, 2)}
                    onChange={(e) => {
                      try {
                        updateNode({
                          ...selectedNode,
                          mappings: JSON.parse(e.target.value),
                        });
                      } catch {
                        // wait for valid JSON
                      }
                    }}
                  />
                </div>
              )}

              {selectedNode.type === "ai_operation" && (
                <div className="space-y-2">
                  <label className="font-medium block">Operation</label>
                  <select
                    className="w-full rounded border border-input bg-background px-2 py-1.5"
                    value={selectedNode.operation ?? "summarize"}
                    onChange={(e) =>
                      updateNode({
                        ...selectedNode,
                        operation: e.target.value as "classify" | "summarize" | "extract",
                      })
                    }
                  >
                    <option value="classify">classify</option>
                    <option value="summarize">summarize</option>
                    <option value="extract">extract</option>
                  </select>
                  <label className="font-medium block">Prompt Template</label>
                  <textarea
                    rows={5}
                    className="w-full rounded border border-input bg-background p-2 font-mono text-[11px]"
                    value={selectedNode.prompt_template ?? ""}
                    onChange={(e) =>
                      updateNode({ ...selectedNode, prompt_template: e.target.value })
                    }
                  />
                  {selectedNode.output_schema && (
                    <div className="space-y-1 rounded border bg-muted/20 p-2">
                      <span className="font-medium block text-[11px]">
                        Structured Output Schema (Pydantic Validated)
                      </span>
                      <div className="flex flex-wrap gap-1">
                        {Array.isArray(selectedNode.output_schema.required) &&
                          (selectedNode.output_schema.required as string[]).map((field) => (
                            <Badge key={field} variant="secondary" className="text-[10px]">
                              {field}
                            </Badge>
                          ))}
                      </div>
                    </div>
                  )}
                </div>
              )}

              {selectedNode.type === "action" && (
                <div className="space-y-2">
                  <label className="font-medium block">Handler</label>
                  <select
                    className="w-full rounded border border-input bg-background px-2 py-1.5"
                    value={selectedNode.handler ?? "slack"}
                    onChange={(e) =>
                      updateNode({
                        ...selectedNode,
                        handler: e.target.value as
                          | "email"
                          | "slack"
                          | "notion"
                          | "github"
                          | "n8n"
                          | "webhook"
                          | "google_sheets",
                      })
                    }
                  >
                    <option value="email">email (Gmail)</option>
                    <option value="slack">slack (Slack)</option>
                    <option value="notion">notion (Notion)</option>
                    <option value="github">github (GitHub)</option>
                    <option value="n8n">n8n (n8n Webhook)</option>
                    <option value="webhook">webhook (Custom Webhook)</option>
                    <option value="google_sheets">google_sheets (Google Sheets)</option>
                  </select>
                  {selectedNode.handler === "google_sheets" ? (
                    <GoogleSheetsActionConfig
                      payload={selectedNode.payload_template ?? {}}
                      workflowId={workflowId}
                      definition={definition}
                      currentNodeId={selectedNode.id}
                      onApplyTargetToAllSheetsNodes={applyGoogleSheetsTargetToAllNodes}
                      onChange={(nextPayload) =>
                        updateNode({
                          ...selectedNode,
                          payload_template: nextPayload,
                        })
                      }
                    />
                  ) : selectedNode.handler === "email" ? (
                    <EmailActionConfig
                      payload={selectedNode.payload_template ?? {}}
                      workflowId={workflowId}
                      definition={definition}
                      currentNodeId={selectedNode.id}
                      onChange={(nextPayload) =>
                        updateNode({
                          ...selectedNode,
                          payload_template: nextPayload,
                        })
                      }
                    />
                  ) : selectedNode.handler === "slack" ? (
                    <SlackActionConfig
                      payload={selectedNode.payload_template ?? {}}
                      workflowId={workflowId}
                      definition={definition}
                      currentNodeId={selectedNode.id}
                      onChange={(nextPayload) =>
                        updateNode({
                          ...selectedNode,
                          payload_template: nextPayload,
                        })
                      }
                    />
                  ) : selectedNode.handler === "notion" ? (
                    <NotionActionConfig
                      payload={selectedNode.payload_template ?? {}}
                      workflowId={workflowId}
                      definition={definition}
                      currentNodeId={selectedNode.id}
                      onChange={(nextPayload) =>
                        updateNode({
                          ...selectedNode,
                          payload_template: nextPayload,
                        })
                      }
                    />
                  ) : selectedNode.handler === "github" ? (
                    <GitHubActionConfig
                      payload={selectedNode.payload_template ?? {}}
                      workflowId={workflowId}
                      definition={definition}
                      currentNodeId={selectedNode.id}
                      onChange={(nextPayload) =>
                        updateNode({
                          ...selectedNode,
                          payload_template: nextPayload,
                        })
                      }
                    />
                  ) : selectedNode.handler === "n8n" ? (
                    <N8NActionConfig
                      payload={selectedNode.payload_template ?? {}}
                      workflowId={workflowId}
                      definition={definition}
                      currentNodeId={selectedNode.id}
                      onChange={(nextPayload) =>
                        updateNode({
                          ...selectedNode,
                          payload_template: nextPayload,
                        })
                      }
                    />
                  ) : selectedNode.handler === "webhook" ? (
                    <WebhookActionConfig
                      payload={selectedNode.payload_template ?? {}}
                      workflowId={workflowId}
                      definition={definition}
                      currentNodeId={selectedNode.id}
                      onChange={(nextPayload) =>
                        updateNode({
                          ...selectedNode,
                          payload_template: nextPayload,
                        })
                      }
                    />
                  ) : (
                    <>
                      <label className="font-medium block">Payload Template (JSON)</label>
                      <textarea
                        rows={4}
                        className="w-full rounded border border-input bg-background p-2 font-mono text-[11px]"
                        value={JSON.stringify(selectedNode.payload_template ?? {}, null, 2)}
                        onChange={(e) => {
                          try {
                            updateNode({
                              ...selectedNode,
                              payload_template: JSON.parse(e.target.value),
                            });
                          } catch {
                            // wait for valid JSON
                          }
                        }}
                      />
                    </>
                  )}
                </div>
              )}

              {selectedNode.type === "approval" && (
                <div className="space-y-2">
                  <label className="font-medium block">Policy</label>
                  <select
                    className="w-full rounded border border-input bg-background px-2 py-1.5"
                    value={selectedNode.policy ?? "high_risk"}
                    onChange={(e) =>
                      updateNode({
                        ...selectedNode,
                        policy: e.target.value as "always" | "high_risk" | "never",
                      })
                    }
                  >
                    <option value="always">always</option>
                    <option value="high_risk">high_risk</option>
                    <option value="never">never</option>
                  </select>
                  <label className="font-medium block">Target Action Node ID</label>
                  <input
                    className="w-full rounded border border-input bg-background px-2 py-1.5"
                    value={selectedNode.action_node_id ?? ""}
                    onChange={(e) =>
                      updateNode({ ...selectedNode, action_node_id: e.target.value })
                    }
                  />
                </div>
              )}

              {selectedNode.type === "wait" && (
                <div className="space-y-1.5">
                  <label className="font-medium block">Delay (seconds)</label>
                  <input
                    type="number"
                    min={1}
                    className="w-full rounded border border-input bg-background px-2 py-1.5"
                    value={selectedNode.delay_seconds ?? 60}
                    onChange={(e) =>
                      updateNode({
                        ...selectedNode,
                        delay_seconds: Math.max(1, Number(e.target.value) || 1),
                      })
                    }
                  />
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Execution History */}
      <div className="border-t border-border p-4 space-y-2 bg-background">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-semibold uppercase text-muted-foreground">
            Execution History
          </h2>
          <Button variant="ghost" size="sm" onClick={refreshRuns}>
            <RefreshCw className="h-3.5 w-3.5 mr-1" />
            Refresh
          </Button>
        </div>
        {runs.length === 0 ? (
          <p className="text-xs text-muted-foreground">No runs yet.</p>
        ) : (
          <div className="grid gap-2 md:grid-cols-2 lg:grid-cols-3">
            {runs.slice(0, 6).map((r) => (
              <Link
                key={r.run_id}
                href={`/workflows/runs/${r.run_id}`}
                className="rounded border border-border p-2.5 text-xs hover:bg-accent/50 transition-colors flex items-center justify-between gap-2"
              >
                <div className="min-w-0">
                  <p className="font-medium truncate">{r.run_id}</p>
                  <p className="text-muted-foreground">
                    {r.trigger_type} ·{" "}
                    {r.created_at ? new Date(r.created_at).toLocaleString() : "—"}
                  </p>
                </div>
                <Badge variant="outline">{r.status}</Badge>
              </Link>
            ))}
          </div>
        )}
      </div>

      {/* Run Confirmation */}
      <Dialog open={runConfirmOpen} onOpenChange={setRunConfirmOpen}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>Run Workflow</DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">
            Start a manual execution of <strong>{workflow.name}</strong>?
          </p>
          {definition.trigger.type === "site_change" && (
            <div className="space-y-2 rounded-md border bg-muted/20 p-3 text-xs">
              <label className="flex items-center gap-2 font-medium cursor-pointer">
                <input
                  type="checkbox"
                  checked={useSampleTestContext}
                  onChange={(e) => setUseSampleTestContext(e.target.checked)}
                />
                Provide sample site-change context for manual test run
              </label>
              {useSampleTestContext && (
                <div className="space-y-2">
                  <div className="flex items-center gap-1.5">
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-6 text-[10px]"
                      onClick={() =>
                        setSampleContextText(
                          JSON.stringify(SAMPLE_RUN_PRESETS.high, null, 2),
                        )
                      }
                    >
                      High Severity Preset
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-6 text-[10px]"
                      onClick={() =>
                        setSampleContextText(
                          JSON.stringify(SAMPLE_RUN_PRESETS.low, null, 2),
                        )
                      }
                    >
                      Low Severity Preset
                    </Button>
                  </div>
                  <textarea
                    rows={7}
                    className="w-full rounded border border-input bg-background p-2 font-mono text-[11px]"
                    value={sampleContextText}
                    onChange={(e) => setSampleContextText(e.target.value)}
                  />
                </div>
              )}
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setRunConfirmOpen(false)}>
              Cancel
            </Button>
            <Button onClick={confirmRunWorkflow}>Run Now</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Publish Confirmation */}
      <Dialog open={publishConfirmOpen} onOpenChange={setPublishConfirmOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Publish Workflow Version</DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">
            Publishing validates the workflow graph and makes this version active for
            triggers and manual runs. Continue?
          </p>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPublishConfirmOpen(false)}>
              Cancel
            </Button>
            <Button onClick={confirmPublish}>Publish</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
