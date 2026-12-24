"use client";

import { useCallback, useEffect, useState } from "react";
import { Check, CheckSquare, RefreshCw, X } from "lucide-react";
import { api } from "@/lib/api";
import type { ApprovalRequest } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

const FILTERS = ["pending", "approved", "rejected", "expired", "all"] as const;

function statusVariant(status: string): "default" | "secondary" | "destructive" | "outline" {
  if (status === "approved") return "default";
  if (status === "rejected" || status === "failed" || status === "expired") return "destructive";
  if (status === "pending" || status === "resolving") return "outline";
  return "secondary";
}

export default function ApprovalsPage() {
  const [filter, setFilter] = useState<(typeof FILTERS)[number]>("pending");
  const [items, setItems] = useState<ApprovalRequest[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [selected, setSelected] = useState<ApprovalRequest | null>(null);
  const [confirmAction, setConfirmAction] = useState<{
    req: ApprovalRequest;
    type: "approve" | "reject";
  } | null>(null);
  const [processingId, setProcessingId] = useState<number | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const data = await api.listApprovals(filter === "all" ? undefined : filter);
      setItems(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load approvals");
    } finally {
      setLoading(false);
    }
  }, [filter]);

  useEffect(() => {
    setLoading(true);
    load();
  }, [load]);

  useEffect(() => {
    if (filter !== "pending" && filter !== "all") return;
    const timer = setInterval(load, 10000);
    return () => clearInterval(timer);
  }, [filter, load]);

  async function executeAction() {
    if (!confirmAction || processingId !== null) return;
    const { req, type } = confirmAction;
    setConfirmAction(null);
    setProcessingId(req.id);
    setError(null);
    setNotice(null);
    try {
      if (type === "approve") {
        const res = await api.approveApproval(req.id);
        setNotice(
          res.success
            ? `Approved #${req.id}: ${res.message}`
            : `Approval #${req.id} executed with failure: ${res.message}`,
        );
      } else {
        await api.rejectApproval(req.id);
        setNotice(`Rejected approval #${req.id}`);
      }
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Action failed");
    } finally {
      setProcessingId(null);
    }
  }

  return (
    <div className="p-6 max-w-5xl mx-auto space-y-6">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Approval Inbox</h1>
          <p className="text-sm text-muted-foreground">
            Review and resolve human-in-the-loop action requests.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={load}>
          <RefreshCw className="h-3.5 w-3.5 mr-1.5" />
          Refresh
        </Button>
      </div>

      <div className="flex flex-wrap gap-1.5">
        {FILTERS.map((f) => (
          <Button
            key={f}
            size="sm"
            variant={filter === f ? "default" : "outline"}
            onClick={() => setFilter(f)}
          >
            {f.charAt(0).toUpperCase() + f.slice(1)}
          </Button>
        ))}
      </div>

      {error && (
        <div className="rounded-md border border-destructive/40 bg-destructive/10 px-4 py-2.5 text-xs text-destructive">
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded-md border border-emerald-500/40 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-700 dark:text-emerald-300">
          {notice}
        </div>
      )}

      {loading ? (
        <div className="py-12 text-center text-sm text-muted-foreground">
          Loading approvals...
        </div>
      ) : items.length === 0 ? (
        <Card>
          <CardContent className="py-12 text-center space-y-2">
            <CheckSquare className="h-8 w-8 mx-auto text-muted-foreground" />
            <p className="text-sm font-medium">No {filter} approvals</p>
            <p className="text-xs text-muted-foreground">
              High-risk or approval-gated actions will appear here.
            </p>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-3">
          {items.map((req) => (
            <Card key={req.id}>
              <CardContent className="py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs">
                <div className="space-y-1 min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="font-semibold">#{req.id}</span>
                    <Badge variant="outline">{req.action_type}</Badge>
                    <Badge variant={statusVariant(req.status)}>{req.status}</Badge>
                    <span className="text-muted-foreground">
                      Risk: {req.risk_score.toFixed(2)}
                    </span>
                  </div>
                  <div className="text-muted-foreground flex flex-wrap gap-x-3 gap-y-0.5">
                    {req.run_id && <span>Run: {req.run_id}</span>}
                    {req.site_id && <span>Site: #{req.site_id}</span>}
                    <span>
                      Created:{" "}
                      {req.created_at ? new Date(req.created_at).toLocaleString() : "—"}
                    </span>
                  </div>
                  {req.error_message && (
                    <p className="text-destructive">{req.error_message}</p>
                  )}
                </div>

                <div className="flex items-center gap-1.5 shrink-0">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setSelected(req)}
                  >
                    Details
                  </Button>
                  {req.status === "pending" && (
                    <>
                      <Button
                        size="sm"
                        disabled={processingId === req.id}
                        onClick={() => setConfirmAction({ req, type: "approve" })}
                      >
                        <Check className="h-3.5 w-3.5 mr-1" />
                        Approve
                      </Button>
                      <Button
                        variant="destructive"
                        size="sm"
                        disabled={processingId === req.id}
                        onClick={() => setConfirmAction({ req, type: "reject" })}
                      >
                        <X className="h-3.5 w-3.5 mr-1" />
                        Reject
                      </Button>
                    </>
                  )}
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      {/* Details Dialog */}
      <Dialog open={!!selected} onOpenChange={(o) => !o && setSelected(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Approval #{selected?.id}</DialogTitle>
          </DialogHeader>
          {selected && (
            <div className="space-y-3 text-xs">
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <span className="text-muted-foreground">Action:</span>{" "}
                  <strong>{selected.action_type}</strong>
                </div>
                <div>
                  <span className="text-muted-foreground">Status:</span>{" "}
                  <strong>{selected.status}</strong>
                </div>
                <div>
                  <span className="text-muted-foreground">Run ID:</span>{" "}
                  <span>{selected.run_id || "—"}</span>
                </div>
                <div>
                  <span className="text-muted-foreground">Resolved:</span>{" "}
                  <span>
                    {selected.resolved_at
                      ? new Date(selected.resolved_at).toLocaleString()
                      : "Pending"}
                  </span>
                </div>
              </div>
              {selected.output && (
                <div>
                  <p className="font-medium mb-1">Execution Output</p>
                  <pre className="rounded bg-muted p-2.5 overflow-x-auto font-mono text-[11px]">
                    {JSON.stringify(selected.output, null, 2)}
                  </pre>
                </div>
              )}
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Confirm Approve/Reject */}
      <Dialog
        open={!!confirmAction}
        onOpenChange={(o) => !o && setConfirmAction(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {confirmAction?.type === "approve" ? "Confirm Approval" : "Confirm Rejection"}
            </DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">
            {confirmAction?.type === "approve"
              ? `Approve and execute ${confirmAction.req.action_type} for request #${confirmAction.req.id}?`
              : `Reject ${confirmAction?.req.action_type} for request #${confirmAction?.req.id}?`}
          </p>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirmAction(null)}>
              Cancel
            </Button>
            <Button
              variant={confirmAction?.type === "reject" ? "destructive" : "default"}
              onClick={executeAction}
            >
              {confirmAction?.type === "approve" ? "Approve" : "Reject"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
