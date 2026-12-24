"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  GitBranch,
  Globe,
  Loader2,
  PauseCircle,
  PlayCircle,
  RefreshCw,
  ShieldAlert,
  Users,
} from "lucide-react";
import { api } from "@/lib/api";
import type { AdminAutomationStatus } from "@/lib/types";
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

function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return "Unknown";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

export default function AdminPlatformAutomationPage() {
  const [status, setStatus] = useState<AdminAutomationStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [unauthorized, setUnauthorized] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [banner, setBanner] = useState<{ type: "success" | "error"; text: string } | null>(
    null,
  );
  const [submitting, setSubmitting] = useState(false);
  const [confirmAction, setConfirmAction] = useState<"pause" | "resume" | null>(null);

  const loadStatus = useCallback(async () => {
    setLoading(true);
    setError(null);
    setUnauthorized(false);
    try {
      const data = await api.getPlatformAutomationStatus();
      setStatus(data);
    } catch (err) {
      const msg =
        err instanceof Error ? err.message : "Failed to load platform automation status";
      if (msg.toLowerCase().includes("administrator")) {
        setUnauthorized(true);
        setStatus(null);
      } else {
        setError(msg);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  const handleConfirm = async () => {
    if (!confirmAction) return;
    setSubmitting(true);
    setBanner(null);
    try {
      const updated =
        confirmAction === "pause"
          ? await api.pausePlatformAutomations()
          : await api.resumePlatformAutomations();
      setStatus(updated);
      setConfirmAction(null);
      setBanner({
        type: "success",
        text:
          confirmAction === "pause"
            ? "Platform-wide global automation pause ENABLED across all accounts and scheduler processes."
            : "Platform-wide global automation pause DISABLED. Eligible automatic executions may now proceed.",
      });
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof Error ? err.message : "Failed to update platform automation state",
      });
    } finally {
      setSubmitting(false);
    }
  };

  if (unauthorized) {
    return (
      <div className="p-6">
        <Card className="max-w-xl border-destructive/50">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base text-destructive">
              <ShieldAlert className="h-5 w-5" />
              Administrator Access Required
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4 text-sm text-muted-foreground">
            <p>
              Platform-wide automation controls are restricted to administrators. Use the
              account-scoped Automation Control Center to manage your own monitors and workflows.
            </p>
            <div className="flex gap-2">
              <Link href="/automations">
                <Button size="sm">Go to My Automations</Button>
              </Link>
              <Link href="/overview">
                <Button size="sm" variant="outline">
                  Back to Overview
                </Button>
              </Link>
            </div>
          </CardContent>
        </Card>
      </div>
    );
  }

  const paused = status?.global_automation_paused ?? false;

  return (
    <div className="space-y-6 p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">
            Platform Automation Kill Switch (Admin)
          </h1>
          <p className="text-sm text-muted-foreground">
            Deployment-wide control over all background monitoring, workflows, AI nodes, and action retries across every account.
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          disabled={loading || submitting}
          onClick={() => void loadStatus()}
        >
          <RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </Button>
      </div>

      {/* Distinct Scope Warning Banner */}
      <div className="flex items-start gap-3 rounded-md border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-xs text-amber-800 dark:text-amber-300">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
        <div className="space-y-1">
          <p className="font-semibold">
            Warning: This control affects EVERY user account across the entire platform.
          </p>
          <p>
            Platform-wide pause (<code className="font-mono">PlatformSettings.global_automation_paused</code>) overrides background automation globally without modifying individual users&apos; <code className="font-mono">User.automation_paused</code>, <code className="font-mono">MonitorSite.active</code>, or <code className="font-mono">WorkflowDefinition.enabled</code> flags. For account-only controls, use{" "}
            <Link href="/automations" className="underline font-medium">
              /automations
            </Link>
            .
          </p>
        </div>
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
            <Button size="sm" variant="outline" onClick={() => void loadStatus()}>
              Retry
            </Button>
          </CardContent>
        </Card>
      )}

      {loading && !status ? (
        <div className="flex items-center justify-center py-12 text-sm text-muted-foreground">
          <Loader2 className="mr-2 h-4 w-4 animate-spin" />
          Loading platform automation status...
        </div>
      ) : status ? (
        <>
          {/* Global Control Card */}
          <Card
            className={
              paused
                ? "border-destructive/50 bg-destructive/5"
                : "border-emerald-500/40 bg-emerald-500/5"
            }
          >
            <CardContent className="flex flex-wrap items-center justify-between gap-4 py-5">
              <div className="space-y-1.5">
                <div className="flex items-center gap-2">
                  {paused ? (
                    <PauseCircle className="h-5 w-5 text-destructive" />
                  ) : (
                    <CheckCircle2 className="h-5 w-5 text-emerald-600" />
                  )}
                  <span className="text-base font-semibold">
                    Platform-Wide Automation Status:
                  </span>
                  <Badge variant={paused ? "destructive" : "default"}>
                    {paused ? "Globally Paused (All Accounts)" : "Active"}
                  </Badge>
                </div>
                <p className="text-xs text-muted-foreground">
                  {paused
                    ? "All scheduled monitors, automatic site-change dispatches, automatic workflow executions, LLM nodes, and automatic action retries are paused across all accounts. Already executing external actions may finish; pending/waiting runs are preserved; manual test workflows remain executable."
                    : "Automatic monitoring schedules, workflow triggers, and retries are allowed to execute across enabled user accounts."}
                </p>
                <p className="text-[11px] text-muted-foreground">
                  Last updated: {formatTimestamp(status.updated_at)}
                </p>
              </div>

              {paused ? (
                <Button
                  size="sm"
                  disabled={submitting}
                  onClick={() => setConfirmAction("resume")}
                >
                  <PlayCircle className="mr-1.5 h-4 w-4" />
                  Global Resume All
                </Button>
              ) : (
                <Button
                  size="sm"
                  variant="destructive"
                  disabled={submitting}
                  onClick={() => setConfirmAction("pause")}
                >
                  <PauseCircle className="mr-1.5 h-4 w-4" />
                  Global Pause All
                </Button>
              )}
            </CardContent>
          </Card>

          {/* Platform-Wide Aggregate Summary Cards */}
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="flex items-center gap-2 text-sm font-medium text-muted-foreground">
                  <Globe className="h-4 w-4" />
                  Monitors (All Accounts)
                </CardTitle>
              </CardHeader>
              <CardContent>
                <div className="text-2xl font-bold">{status.active_monitors_count}</div>
                <p className="text-xs text-muted-foreground">
                  Active out of {status.total_monitors_count} total
                </p>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="flex items-center gap-2 text-sm font-medium text-muted-foreground">
                  <GitBranch className="h-4 w-4" />
                  Workflows (All Accounts)
                </CardTitle>
              </CardHeader>
              <CardContent>
                <div className="text-2xl font-bold">{status.enabled_workflows_count}</div>
                <p className="text-xs text-muted-foreground">
                  Enabled out of {status.total_workflows_count} total
                </p>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="flex items-center gap-2 text-sm font-medium text-muted-foreground">
                  <Clock className="h-4 w-4" />
                  Queued Workflow Runs
                </CardTitle>
              </CardHeader>
              <CardContent>
                <div className="text-2xl font-bold">
                  {status.pending_workflow_runs_count + status.waiting_workflow_runs_count}
                </div>
                <p className="text-xs text-muted-foreground">
                  {status.pending_workflow_runs_count} pending · {status.waiting_workflow_runs_count} waiting · {status.running_workflow_runs_count} running
                </p>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="flex items-center gap-2 text-sm font-medium text-muted-foreground">
                  <Users className="h-4 w-4" />
                  Retries & Account Pauses
                </CardTitle>
              </CardHeader>
              <CardContent>
                <div className="text-2xl font-bold">
                  {status.retry_scheduled_actions_count}
                </div>
                <p className="text-xs text-muted-foreground">
                  Retry-scheduled actions · {status.users_paused_count} user-paused account(s)
                </p>
              </CardContent>
            </Card>
          </div>
        </>
      ) : null}

      {/* Confirmation Dialog */}
      <Dialog
        open={confirmAction !== null}
        onOpenChange={(open) => {
          if (!open) setConfirmAction(null);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <AlertTriangle className="h-5 w-5 text-destructive" />
              {confirmAction === "pause"
                ? "Enable Platform-Wide Global Pause?"
                : "Disable Platform-Wide Global Pause?"}
            </DialogTitle>
          </DialogHeader>
          <div className="space-y-2 text-sm text-muted-foreground">
            {confirmAction === "pause" ? (
              <>
                <p>
                  This action affects <strong className="text-foreground">EVERY user account</strong>{" "}
                  and every scheduler/worker process on the platform.
                </p>
                <p>
                  Scheduled monitors, automatic workflow triggers, new LLM nodes, and automatic action
                  retries will stop immediately. Already executing external actions may finish safely,
                  queued runs stay preserved (pending/waiting), and manual workflow executions remain
                  available.
                </p>
              </>
            ) : (
              <p>
                This will lift the platform-wide kill switch across all accounts. Any monitor with{" "}
                <code className="font-mono">active=true</code>, workflow with{" "}
                <code className="font-mono">enabled=true</code> (whose owner is not individually
                paused), and deferred runs/retries will become eligible to execute again.
              </p>
            )}
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              disabled={submitting}
              onClick={() => setConfirmAction(null)}
            >
              Cancel
            </Button>
            <Button
              variant={confirmAction === "pause" ? "destructive" : "default"}
              disabled={submitting}
              onClick={() => void handleConfirm()}
            >
              {submitting ? "Updating..." : "Confirm"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
