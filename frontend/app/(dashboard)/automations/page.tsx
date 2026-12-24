"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  Clock,
  GitBranch,
  Globe,
  Loader2,
  Pause,
  PauseCircle,
  Play,
  PlayCircle,
  RefreshCw,
} from "lucide-react";
import { api } from "@/lib/api";
import type {
  AutomationOverview,
  AutomationWorkflowRun,
} from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return "Never";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

function statusBadgeVariant(
  status: string,
): "default" | "secondary" | "destructive" | "outline" {
  switch (status) {
    case "completed":
    case "running":
      return "default";
    case "waiting":
    case "pending":
      return "secondary";
    case "failed":
    case "cancelled":
      return "destructive";
    default:
      return "outline";
  }
}

export default function AutomationsPage() {
  const [overview, setOverview] = useState<AutomationOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [banner, setBanner] = useState<{ type: "success" | "error"; text: string } | null>(
    null,
  );
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const [confirmGlobalAction, setConfirmGlobalAction] = useState<
    "pause" | "resume" | null
  >(null);
  const [confirmCancelRun, setConfirmCancelRun] =
    useState<AutomationWorkflowRun | null>(null);

  const loadOverview = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.getAutomationOverview(25);
      setOverview(data);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to load automation overview",
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadOverview();
  }, [loadOverview]);

  const handleGlobalConfirm = async () => {
    if (!confirmGlobalAction) return;
    const key = `global-${confirmGlobalAction}`;
    setBusyKey(key);
    setBanner(null);
    try {
      if (confirmGlobalAction === "pause") {
        await api.pauseAllAutomations();
        setBanner({
          type: "success",
          text: "Global automation pause enabled. Automatic monitors and workflows are deferred; individual settings are preserved.",
        });
      } else {
        await api.resumeAllAutomations();
        setBanner({
          type: "success",
          text: "Global automation pause lifted. Enabled monitors and workflows may now execute normally.",
        });
      }
      setConfirmGlobalAction(null);
      await loadOverview();
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof Error ? err.message : "Failed to update global pause state",
      });
    } finally {
      setBusyKey(null);
    }
  };

  const handleToggleMonitor = async (siteId: number, nextActive: boolean) => {
    const key = `monitor-${siteId}`;
    setBusyKey(key);
    setBanner(null);
    try {
      await api.updateSite(siteId, { active: nextActive });
      setBanner({
        type: "success",
        text: `Monitor #${siteId} ${nextActive ? "resumed" : "paused"}.`,
      });
      await loadOverview();
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof Error ? err.message : "Failed to update monitor",
      });
    } finally {
      setBusyKey(null);
    }
  };

  const handleToggleWorkflow = async (wfId: number, nextEnabled: boolean) => {
    const key = `workflow-${wfId}`;
    setBusyKey(key);
    setBanner(null);
    try {
      await api.updateWorkflow(wfId, { enabled: nextEnabled });
      setBanner({
        type: "success",
        text: `Workflow #${wfId} ${nextEnabled ? "enabled" : "paused"}.`,
      });
      await loadOverview();
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof Error ? err.message : "Failed to update workflow",
      });
    } finally {
      setBusyKey(null);
    }
  };

  const handleCancelRun = async (run: AutomationWorkflowRun) => {
    const key = `cancel-${run.run_id}`;
    setBusyKey(key);
    setBanner(null);
    try {
      await api.cancelWorkflowRun(run.run_id, "Cancelled from Automation Control Center");
      setConfirmCancelRun(null);
      setBanner({
        type: "success",
        text:
          run.status === "running"
            ? `Cooperative cancellation requested for ${run.run_id}. Current action may finish before stopping.`
            : `Workflow run ${run.run_id} cancelled.`,
      });
      await loadOverview();
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof Error ? err.message : "Failed to cancel workflow run",
      });
    } finally {
      setBusyKey(null);
    }
  };

  const siteNameById = new Map(
    (overview?.monitors ?? []).map((m) => [m.id, m.name]),
  );

  const isGloballyPaused = overview?.automation_paused ?? false;
  const isPlatformGlobalPaused = overview?.platform_global_paused ?? false;

  return (
    <div className="space-y-6 p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">
            Automation Control Center
          </h1>
          <p className="text-sm text-muted-foreground">
            Manage global automation pause, scheduled monitors, workflows, and active executions.
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() => void loadOverview()}
          disabled={loading || busyKey !== null}
        >
          <RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </Button>
      </div>

      {banner && (
        <div
          className={`rounded-md border px-4 py-2.5 text-sm ${
            banner.type === "success"
              ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
              : "border-destructive/40 bg-destructive/10 text-destructive"
          }`}
        >
          {banner.text}
        </div>
      )}

      {error && (
        <Card className="border-destructive/50">
          <CardContent className="flex items-center justify-between py-4 text-sm text-destructive">
            <span>{error}</span>
            <Button size="sm" variant="outline" onClick={() => void loadOverview()}>
              Retry
            </Button>
          </CardContent>
        </Card>
      )}

      {isPlatformGlobalPaused && (
        <div className="flex items-start gap-3 rounded-md border border-destructive/40 bg-destructive/10 px-4 py-3 text-sm text-destructive">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
          <div className="space-y-0.5">
            <p className="font-semibold">
              Platform-Wide Automation Pause Active (Read-Only)
            </p>
            <p className="text-xs">
              An administrator has paused all scheduled monitoring, automatic workflow triggers, and action retries across the platform. Your account and individual monitor/workflow settings remain preserved until platform-wide automation is resumed.
            </p>
          </div>
        </div>
      )}

      {/* A. Global Automation Control */}
      <Card
        className={
          isGloballyPaused
            ? "border-amber-500/50 bg-amber-500/5"
            : "border-emerald-500/30 bg-emerald-500/5"
        }
      >
        <CardContent className="flex flex-wrap items-center justify-between gap-4 py-5">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              {isGloballyPaused ? (
                <PauseCircle className="h-5 w-5 text-amber-600" />
              ) : (
                <CheckCircle2 className="h-5 w-5 text-emerald-600" />
              )}
              <span className="text-base font-semibold">
                Global Background Automation:
              </span>
              <Badge variant={isGloballyPaused ? "secondary" : "default"}>
                {isGloballyPaused ? "Globally Paused" : "Active"}
              </Badge>
            </div>
            <p className="text-xs text-muted-foreground">
              {isGloballyPaused
                ? "Scheduled monitors and automatic workflow runs are paused without altering individual active/enabled settings. Manual test runs remain enabled."
                : "Automatic scheduled monitors and site-change workflows are permitted to execute for their enabled schedules."}
            </p>
          </div>

          {isGloballyPaused ? (
            <Button
              size="sm"
              disabled={loading || busyKey !== null}
              onClick={() => setConfirmGlobalAction("resume")}
            >
              <PlayCircle className="mr-1.5 h-4 w-4" />
              Resume All Automations
            </Button>
          ) : (
            <Button
              size="sm"
              variant="destructive"
              disabled={loading || busyKey !== null}
              onClick={() => setConfirmGlobalAction("pause")}
            >
              <PauseCircle className="mr-1.5 h-4 w-4" />
              Pause All Automations
            </Button>
          )}
        </CardContent>
      </Card>

      {loading && !overview ? (
        <div className="flex items-center justify-center py-12 text-sm text-muted-foreground">
          <Loader2 className="mr-2 h-4 w-4 animate-spin" />
          Loading automation overview...
        </div>
      ) : overview ? (
        <Tabs defaultValue="monitors" className="space-y-4">
          <TabsList>
            <TabsTrigger value="monitors">
              Monitors ({overview.monitors.length})
            </TabsTrigger>
            <TabsTrigger value="workflows">
              Workflows ({overview.workflows.length})
            </TabsTrigger>
            <TabsTrigger value="workflow-runs">
              Workflow Runs ({overview.workflow_runs.length})
            </TabsTrigger>
            <TabsTrigger value="monitoring-runs">
              Monitoring Runs ({overview.monitoring_runs.length})
            </TabsTrigger>
          </TabsList>

          {/* B. Monitoring Sites */}
          <TabsContent value="monitors">
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Globe className="h-4 w-4" />
                  Scheduled Monitoring Sites
                </CardTitle>
              </CardHeader>
              <CardContent>
                {overview.monitors.length === 0 ? (
                  <p className="py-6 text-center text-sm text-muted-foreground">
                    No monitoring sites configured yet.
                  </p>
                ) : (
                  <div className="divide-y">
                    {overview.monitors.map((m) => (
                      <div
                        key={m.id}
                        className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm"
                      >
                        <div className="min-w-0 space-y-0.5">
                          <div className="flex items-center gap-2">
                            <Link
                              href={`/sites/${m.id}`}
                              className="truncate font-medium hover:underline"
                            >
                              {m.name}
                            </Link>
                            <Badge variant={m.active ? "default" : "secondary"}>
                              {m.active ? "Active" : "Paused"}
                            </Badge>
                            {isGloballyPaused && m.active && (
                              <Badge variant="outline" className="text-[10px]">
                                Deferred (Global Pause)
                              </Badge>
                            )}
                          </div>
                          <div className="flex flex-wrap gap-3 text-xs text-muted-foreground">
                            <span>Schedule: {m.schedule_cron}</span>
                            <span>Last check: {formatTimestamp(m.last_checked_at)}</span>
                          </div>
                        </div>

                        <Button
                          size="sm"
                          variant="outline"
                          disabled={busyKey === `monitor-${m.id}`}
                          onClick={() => void handleToggleMonitor(m.id, !m.active)}
                        >
                          {busyKey === `monitor-${m.id}` ? (
                            <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                          ) : m.active ? (
                            <Pause className="mr-1.5 h-3.5 w-3.5" />
                          ) : (
                            <Play className="mr-1.5 h-3.5 w-3.5" />
                          )}
                          {m.active ? "Pause" : "Resume"}
                        </Button>
                      </div>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>
          </TabsContent>

          {/* C. Workflows */}
          <TabsContent value="workflows">
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base">
                  <GitBranch className="h-4 w-4" />
                  Workflow Definitions
                </CardTitle>
              </CardHeader>
              <CardContent>
                {overview.workflows.length === 0 ? (
                  <p className="py-6 text-center text-sm text-muted-foreground">
                    No workflows configured yet.
                  </p>
                ) : (
                  <div className="divide-y">
                    {overview.workflows.map((w) => (
                      <div
                        key={w.id}
                        className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm"
                      >
                        <div className="min-w-0 space-y-0.5">
                          <div className="flex items-center gap-2">
                            <Link
                              href={`/workflows/${w.id}`}
                              className="truncate font-medium hover:underline"
                            >
                              {w.name}
                            </Link>
                            <Badge variant={w.enabled ? "default" : "secondary"}>
                              {w.enabled ? "Enabled" : "Paused"}
                            </Badge>
                            <Badge variant="outline">{w.trigger_type}</Badge>
                          </div>
                          <div className="flex flex-wrap gap-3 text-xs text-muted-foreground">
                            {w.site_id != null && (
                              <span>
                                Site: {siteNameById.get(w.site_id) ?? `#${w.site_id}`}
                              </span>
                            )}
                            {w.schedule_cron && <span>Cron: {w.schedule_cron}</span>}
                          </div>
                        </div>

                        <Button
                          size="sm"
                          variant="outline"
                          disabled={busyKey === `workflow-${w.id}`}
                          onClick={() => void handleToggleWorkflow(w.id, !w.enabled)}
                        >
                          {busyKey === `workflow-${w.id}` ? (
                            <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                          ) : w.enabled ? (
                            <Pause className="mr-1.5 h-3.5 w-3.5" />
                          ) : (
                            <Play className="mr-1.5 h-3.5 w-3.5" />
                          )}
                          {w.enabled ? "Pause" : "Resume"}
                        </Button>
                      </div>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>
          </TabsContent>

          {/* D. Workflow Executions */}
          <TabsContent value="workflow-runs">
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Clock className="h-4 w-4" />
                  Recent Workflow Executions
                </CardTitle>
              </CardHeader>
              <CardContent>
                {overview.workflow_runs.length === 0 ? (
                  <p className="py-6 text-center text-sm text-muted-foreground">
                    No workflow runs recorded yet.
                  </p>
                ) : (
                  <div className="divide-y">
                    {overview.workflow_runs.map((r) => {
                      const canCancel =
                        r.status === "pending" ||
                        r.status === "waiting" ||
                        r.status === "running";

                      return (
                        <div
                          key={r.run_id}
                          className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm"
                        >
                          <div className="min-w-0 space-y-0.5">
                            <div className="flex flex-wrap items-center gap-2">
                              <Link
                                href={`/workflows/runs/${encodeURIComponent(r.run_id)}`}
                                className="font-medium hover:underline"
                              >
                                {r.workflow_name ?? `Workflow #${r.workflow_id}`}
                              </Link>
                              <Badge variant={statusBadgeVariant(r.status)}>
                                {r.status}
                              </Badge>
                              <Badge variant="outline">{r.trigger_type}</Badge>
                            </div>
                            <div className="flex flex-wrap gap-3 text-xs text-muted-foreground">
                              <span className="font-mono">{r.run_id}</span>
                              <span>Created: {formatTimestamp(r.created_at)}</span>
                              <span>Updated: {formatTimestamp(r.updated_at)}</span>
                              {r.status === "waiting" && r.resume_at && (
                                <span>Resumes: {formatTimestamp(r.resume_at)}</span>
                              )}
                            </div>
                            {r.error_message && (
                              <p className="text-xs text-muted-foreground">
                                {r.error_message}
                              </p>
                            )}
                          </div>

                          {canCancel && (
                            <Button
                              size="sm"
                              variant="destructive"
                              disabled={busyKey === `cancel-${r.run_id}`}
                              onClick={() => {
                                if (r.status === "running") {
                                  setConfirmCancelRun(r);
                                } else {
                                  void handleCancelRun(r);
                                }
                              }}
                            >
                              {busyKey === `cancel-${r.run_id}` ? (
                                <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                              ) : (
                                <Ban className="mr-1.5 h-3.5 w-3.5" />
                              )}
                              Cancel
                            </Button>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </CardContent>
            </Card>
          </TabsContent>

          {/* E. Monitoring Executions */}
          <TabsContent value="monitoring-runs">
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Clock className="h-4 w-4" />
                  Recent Monitoring Executions
                </CardTitle>
              </CardHeader>
              <CardContent>
                {overview.monitoring_runs.length === 0 ? (
                  <p className="py-6 text-center text-sm text-muted-foreground">
                    No monitoring runs recorded yet.
                  </p>
                ) : (
                  <div className="divide-y">
                    {overview.monitoring_runs.map((mr) => (
                      <div
                        key={mr.run_id}
                        className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm"
                      >
                        <div className="min-w-0 space-y-0.5">
                          <div className="flex items-center gap-2">
                            <Link
                              href={`/sites/${mr.site_id}`}
                              className="font-medium hover:underline"
                            >
                              {mr.site_name}
                            </Link>
                            <Badge variant={statusBadgeVariant(mr.status)}>
                              {mr.status}
                            </Badge>
                          </div>
                          <div className="flex flex-wrap gap-3 text-xs text-muted-foreground">
                            <span className="font-mono">{mr.run_id}</span>
                            <span>Created: {formatTimestamp(mr.created_at)}</span>
                            {mr.started_at && (
                              <span>Started: {formatTimestamp(mr.started_at)}</span>
                            )}
                            {mr.completed_at && (
                              <span>Completed: {formatTimestamp(mr.completed_at)}</span>
                            )}
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>
          </TabsContent>
        </Tabs>
      ) : null}

      {/* Global Pause/Resume Confirmation Dialog */}
      <Dialog
        open={confirmGlobalAction !== null}
        onOpenChange={(open) => {
          if (!open) setConfirmGlobalAction(null);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <AlertTriangle className="h-5 w-5 text-amber-500" />
              {confirmGlobalAction === "pause"
                ? "Pause All Background Automations?"
                : "Resume All Background Automations?"}
            </DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">
            {confirmGlobalAction === "pause"
              ? "This will defer scheduled site monitoring and automatic workflow triggers for your account. Individual monitor active and workflow enabled settings are preserved, queued runs will not be deleted, and manual workflow tests remain available."
              : "This will re-enable automatic scheduled monitoring and deferred background workflow executions according to each monitor's active and workflow's enabled setting."}
          </p>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setConfirmGlobalAction(null)}
              disabled={busyKey !== null}
            >
              Cancel
            </Button>
            <Button
              variant={confirmGlobalAction === "pause" ? "destructive" : "default"}
              disabled={busyKey !== null}
              onClick={() => void handleGlobalConfirm()}
            >
              {busyKey !== null ? "Updating..." : "Confirm"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Running Workflow Cooperative Cancellation Dialog */}
      <Dialog
        open={confirmCancelRun !== null}
        onOpenChange={(open) => {
          if (!open) setConfirmCancelRun(null);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <AlertTriangle className="h-5 w-5 text-destructive" />
              Cancel Running Workflow?
            </DialogTitle>
          </DialogHeader>
          <div className="space-y-2 text-sm text-muted-foreground">
            <p>
              Run <span className="font-mono text-foreground">{confirmCancelRun?.run_id}</span> is
              currently running.
            </p>
            <p>
              Cancellation is cooperative: if an external action or HTTP call is already in
              flight, it may complete before cancellation takes effect at the next node boundary,
              preventing subsequent AI/LLM or action nodes from executing.
            </p>
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setConfirmCancelRun(null)}
              disabled={busyKey !== null}
            >
              Keep Running
            </Button>
            <Button
              variant="destructive"
              disabled={busyKey !== null || !confirmCancelRun}
              onClick={() => {
                if (confirmCancelRun) void handleCancelRun(confirmCancelRun);
              }}
            >
              {busyKey !== null ? "Cancelling..." : "Cancel Run"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
