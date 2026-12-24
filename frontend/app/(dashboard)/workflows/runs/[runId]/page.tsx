"use client";

import { useCallback, useEffect, useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import { ArrowLeft, ChevronDown, ChevronRight, RefreshCw } from "lucide-react";
import { api } from "@/lib/api";
import type { WorkflowRun } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

const TERMINAL_STATUSES = new Set(["completed", "failed", "cancelled"]);

function statusVariant(status: string): "default" | "secondary" | "destructive" | "outline" {
  if (status === "completed") return "default";
  if (status === "failed" || status === "cancelled") return "destructive";
  if (status === "waiting") return "outline";
  return "secondary";
}

export default function WorkflowRunInspectorPage() {
  const params = useParams<{ runId: string }>();
  const runId = params.runId;

  const [run, setRun] = useState<WorkflowRun | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [expandedNodes, setExpandedNodes] = useState<Record<string, boolean>>({});

  const loadRun = useCallback(async () => {
    try {
      const data = await api.getWorkflowRun(runId);
      setRun(data);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load workflow run");
    } finally {
      setLoading(false);
    }
  }, [runId]);

  useEffect(() => {
    loadRun();
  }, [loadRun]);

  useEffect(() => {
    if (!run || TERMINAL_STATUSES.has(run.status)) return;
    const timer = setInterval(() => {
      loadRun();
    }, 3000);
    return () => clearInterval(timer);
  }, [run, loadRun]);

  function toggleNode(nodeId: string) {
    setExpandedNodes((prev) => ({ ...prev, [nodeId]: !prev[nodeId] }));
  }

  if (loading) {
    return <div className="p-6 text-sm text-muted-foreground">Loading run inspector...</div>;
  }

  if (!run) {
    return (
      <div className="p-6 space-y-3">
        <p className="text-sm text-destructive">{error || "Workflow run not found"}</p>
        <Link href="/workflows">
          <Button variant="outline" size="sm">Back to Workflows</Button>
        </Link>
      </div>
    );
  }

  return (
    <div className="p-6 max-w-5xl mx-auto space-y-6">
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <Link href={`/workflows/${run.workflow_id}`}>
            <Button variant="ghost" size="sm">
              <ArrowLeft className="h-4 w-4 mr-1" />
              Workflow #{run.workflow_id}
            </Button>
          </Link>
          <h1 className="text-lg font-semibold truncate">{run.run_id}</h1>
          <Badge variant={statusVariant(run.status)}>{run.status}</Badge>
        </div>
        <Button variant="outline" size="sm" onClick={loadRun}>
          <RefreshCw className="h-3.5 w-3.5 mr-1.5" />
          Refresh
        </Button>
      </div>

      {error && (
        <div className="rounded-md border border-destructive/40 bg-destructive/10 px-4 py-2 text-xs text-destructive">
          {error}
        </div>
      )}

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm">Run Summary</CardTitle>
        </CardHeader>
        <CardContent className="grid grid-cols-2 md:grid-cols-4 gap-4 text-xs">
          <div>
            <p className="text-muted-foreground">Trigger</p>
            <p className="font-medium">{run.trigger_type}</p>
          </div>
          <div>
            <p className="text-muted-foreground">Version ID</p>
            <p className="font-medium">#{run.workflow_version_id}</p>
          </div>
          <div>
            <p className="text-muted-foreground">Started</p>
            <p className="font-medium">
              {run.started_at ? new Date(run.started_at).toLocaleString() : "—"}
            </p>
          </div>
          <div>
            <p className="text-muted-foreground">Completed</p>
            <p className="font-medium">
              {run.completed_at ? new Date(run.completed_at).toLocaleString() : "—"}
            </p>
          </div>
          {run.error_message && (
            <div className="col-span-2 md:col-span-4 rounded border border-destructive/40 bg-destructive/10 p-2.5 text-destructive">
              <strong>Error:</strong> {run.error_message}
            </div>
          )}
        </CardContent>
      </Card>

      <div className="space-y-3">
        <h2 className="text-sm font-semibold">Node Execution History</h2>
        {!run.nodes || run.nodes.length === 0 ? (
          <Card>
            <CardContent className="py-8 text-center text-xs text-muted-foreground">
              No node executions recorded yet.
            </CardContent>
          </Card>
        ) : (
          run.nodes.map((nr) => {
            const expanded = !!expandedNodes[nr.node_id];
            return (
              <Card key={nr.node_id}>
                <CardContent className="py-3 space-y-2 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <button
                        onClick={() => toggleNode(nr.node_id)}
                        className="text-muted-foreground hover:text-foreground"
                      >
                        {expanded ? (
                          <ChevronDown className="h-4 w-4" />
                        ) : (
                          <ChevronRight className="h-4 w-4" />
                        )}
                      </button>
                      <span className="font-semibold">{nr.node_id}</span>
                      <Badge variant="outline">{nr.node_type}</Badge>
                      <Badge variant={statusVariant(nr.status)}>{nr.status}</Badge>
                    </div>
                    <span className="text-muted-foreground">
                      Attempts: {nr.attempt_count}
                    </span>
                  </div>

                  {nr.error_message && (
                    <div className="rounded border border-destructive/40 bg-destructive/10 px-2.5 py-1.5 text-destructive">
                      {nr.error_message}
                    </div>
                  )}

                  {expanded && (
                    <div className="pt-2 border-t border-border space-y-2">
                      <div className="flex gap-6 text-muted-foreground">
                        <span>
                          Started:{" "}
                          {nr.started_at ? new Date(nr.started_at).toLocaleString() : "—"}
                        </span>
                        <span>
                          Completed:{" "}
                          {nr.completed_at
                            ? new Date(nr.completed_at).toLocaleString()
                            : "—"}
                        </span>
                      </div>
                      <div>
                        <p className="font-medium mb-1">Output JSON</p>
                        {nr.output_json ? (
                          <pre className="rounded bg-muted p-2.5 overflow-x-auto font-mono text-[11px]">
                            {JSON.stringify(nr.output_json, null, 2)}
                          </pre>
                        ) : (
                          <p className="text-muted-foreground">No output</p>
                        )}
                      </div>
                    </div>
                  )}
                </CardContent>
              </Card>
            );
          })
        )}
      </div>
    </div>
  );
}
