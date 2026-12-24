"use client";

import { useEffect, useState, useCallback } from "react";
import { useRouter, useParams } from "next/navigation";
import { api } from "@/lib/api";
import type { SiteHistory, Change, Diff } from "@/lib/types";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Separator } from "@/components/ui/separator";
import { ArrowLeft, Play, ExternalLink, Clock } from "lucide-react";
import Link from "next/link";
import { formatDistanceToNow } from "@/lib/utils";

export default function SiteDetailPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [history, setHistory] = useState<SiteHistory | null>(null);
  const [selectedChange, setSelectedChange] = useState<Change | null>(null);
  const [diff, setDiff] = useState<Diff | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [triggering, setTriggering] = useState(false);

  const load = useCallback(async () => {
    try {
      const h = await api.getSiteHistory(Number(id));
      setHistory(h);
      if (h.changes.length > 0 && !selectedChange) {
        setSelectedChange(h.changes[0]);
      }
    } catch {
      router.replace("/login");
    }
  }, [id, router, selectedChange]);

  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    if (!selectedChange) return;
    setDiffLoading(true);
    api.getDiff(selectedChange.id)
      .then(setDiff)
      .finally(() => setDiffLoading(false));
  }, [selectedChange]);

  async function triggerNow() {
    setTriggering(true);
    await api.triggerCheck(Number(id));
    setTimeout(load, 4000);
    setTriggering(false);
  }

  const site = history?.site;
  const latestCheckHasNoNewChange = Boolean(
    history?.snapshots[0]?.scraped_at &&
    selectedChange?.detected_at &&
    new Date(history.snapshots[0].scraped_at).getTime() > new Date(selectedChange.detected_at).getTime()
  );

  const scoreVariant = (score: number) => {
    if (score >= 30) return "destructive";
    if (score >= 15) return "secondary";
    return "outline";
  };

  return (
    <div className="p-6 space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <Link href="/sites">
            <Button variant="ghost" size="icon" className="h-8 w-8">
              <ArrowLeft className="h-4 w-4" />
            </Button>
          </Link>
          <div>
            {site ? (
              <>
                <h1 className="text-base font-semibold text-foreground line-clamp-1">{site.instruction}</h1>
                <div className="flex flex-wrap items-center gap-2 mt-0.5">
                  {site.url && (
                    <a href={site.url} target="_blank" rel="noopener noreferrer"
                      className="text-xs text-muted-foreground hover:text-foreground flex items-center gap-1">
                      <ExternalLink className="h-3 w-3" />{new URL(site.url).hostname}
                    </a>
                  )}
                  <Badge variant="outline" className="text-xs">{site.use_case}</Badge>
                  <span className="text-xs text-muted-foreground">threshold {site.threshold}%</span>
                  {site.monitoring_intent && site.monitoring_intent.entity_type !== "content" && (
                    <Badge variant="secondary" className="text-xs">
                      {site.monitoring_intent.entity_name} ({site.monitoring_intent.metric_name}) · {site.monitoring_intent.extraction_strategy}
                    </Badge>
                  )}
                  {site.monitoring_intent?.is_ambiguous && (
                    <Badge variant="destructive" className="text-xs">
                      Ambiguous instruction
                    </Badge>
                  )}
                </div>
              </>
            ) : <Skeleton className="h-6 w-64" />}
          </div>
        </div>
        <Button size="sm" variant="outline" onClick={triggerNow} disabled={triggering} className="gap-1.5">
          {triggering ? (
            <span className="h-4 w-4 animate-spin border-2 border-current border-t-transparent rounded-full" />
          ) : <Play className="h-4 w-4" />}
          Run now
        </Button>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Change timeline */}
        <Card className="lg:col-span-1">
          <CardHeader className="pb-3">
            <CardTitle className="text-sm font-medium">Change History</CardTitle>
          </CardHeader>
          <CardContent className="p-0">
            {!history ? (
              <div className="p-4 space-y-2">{Array.from({ length: 5 }).map((_, i) => <Skeleton key={i} className="h-10 w-full" />)}</div>
            ) : history.changes.length === 0 ? (
              <p className="text-sm text-muted-foreground p-4 text-center">No changes recorded yet.<br/>Click &ldquo;Run now&rdquo; to check.</p>
            ) : (
              <ul>
                {history.changes.map((c, i) => (
                  <li key={c.id}>
                    <button
                      onClick={() => setSelectedChange(c)}
                      className={`w-full text-left px-4 py-3 flex items-center justify-between hover:bg-accent/50 transition-colors ${selectedChange?.id === c.id ? "bg-accent" : ""}`}
                    >
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge variant={scoreVariant(c.metric_value ?? c.change_score)} className="font-mono text-xs">
                            {c.change_metric === "entity_percent" && c.metric_value != null
                              ? c.entity_price?.percent_change != null
                                ? `${c.entity_price.symbol} ${c.entity_price.percent_change >= 0 ? "+" : ""}${c.entity_price.percent_change.toFixed(2)}%`
                                : `${c.metric_value.toFixed(1)}% entity change`
                              : c.change_metric === "entity_percent_unavailable"
                                ? `${c.entity_price?.symbol ?? "Entity"} price ${c.entity_price?.extraction_status ?? "missing"}`
                                : c.change_metric === "meaningful_change"
                                  ? "Meaningful change"
                                  : `${c.change_score.toFixed(1)}% content change`}
                          </Badge>
                          {c.entity_price && (
                            <Badge variant="outline" className="font-mono text-[10px]">
                              {c.change_score.toFixed(1)}% page diff
                            </Badge>
                          )}
                          {c.action_deliveries.map((delivery, index) => (
                            <span
                              key={`${delivery.action_type}-${delivery.approval_request_id ?? index}`}
                              className={`text-[10px] ${
                                delivery.status === "succeeded"
                                  ? "text-emerald-500"
                                  : ["failed", "dead_letter", "outcome_unknown", "rejected", "expired"].includes(delivery.status)
                                    ? "text-red-400"
                                    : "text-muted-foreground"
                              }`}
                            >
                              {delivery.action_type}: {delivery.status.replaceAll("_", " ")}
                            </span>
                          ))}
                          {c.alert_sent && c.action_deliveries.length === 0 && (
                            <span className="text-xs text-amber-500">Email sent</span>
                          )}
                        </div>
                        <p className="text-xs text-muted-foreground mt-1 flex items-center gap-1">
                          <Clock className="h-3 w-3" />{formatDistanceToNow(c.detected_at)}
                        </p>
                      </div>
                      <div className="text-xs text-muted-foreground text-right">
                        <span className="text-green-500">+{c.added_lines}</span>
                        {" / "}
                        <span className="text-red-400">−{c.removed_lines}</span>
                      </div>
                    </button>
                    {i < history.changes.length - 1 && <Separator />}
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>

        <Card className="lg:col-span-1">
          <CardHeader className="pb-3">
            <CardTitle className="text-sm font-medium">Checks</CardTitle>
          </CardHeader>
          <CardContent className="p-0">
            {!history ? (
              <div className="p-4 space-y-2">
                {Array.from({ length: 3 }).map((_, i) => <Skeleton key={i} className="h-10 w-full" />)}
              </div>
            ) : history.snapshots.length === 0 ? (
              <p className="text-sm text-muted-foreground p-4 text-center">No checks completed yet.</p>
            ) : (
              <ul>
                {history.snapshots.map((snapshot, i) => (
                  <li key={snapshot.id} className="px-4 py-3 border-b border-border last:border-0">
                    <div className="flex items-center justify-between gap-3">
                      <span className={`text-xs font-medium ${snapshot.status === "success" ? "text-green-500" : "text-destructive"}`}>
                        {snapshot.status === "success" ? "Successful check" : "Check failed"}
                      </span>
                      <span className="text-xs text-muted-foreground">
                        {formatDistanceToNow(snapshot.scraped_at)}
                      </span>
                    </div>
                    {snapshot.status === "success" ? (
                      <p className="text-xs text-muted-foreground mt-1">
                        {snapshot.content_length.toLocaleString()} characters captured
                        {i === 0 ? " · latest" : ""}
                      </p>
                    ) : snapshot.error_message ? (
                      <p className="text-xs text-destructive mt-1 line-clamp-2">{snapshot.error_message}</p>
                    ) : null}
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>

        {/* Diff viewer */}
        <Card className="lg:col-span-2">
          <CardHeader className="pb-3">
            <CardTitle className="text-sm font-medium">
              {selectedChange ? (
                <span className="flex flex-wrap items-center gap-2">
                  Diff — <Badge variant={scoreVariant(selectedChange.metric_value ?? selectedChange.change_score)} className="font-mono text-xs">
                    {selectedChange.change_metric === "entity_percent" && selectedChange.metric_value != null
                      ? selectedChange.entity_price?.percent_change != null
                        ? `${selectedChange.entity_price.symbol} ${selectedChange.entity_price.percent_change >= 0 ? "+" : ""}${selectedChange.entity_price.percent_change.toFixed(2)}%`
                        : `${selectedChange.metric_value.toFixed(1)}% entity change`
                      : selectedChange.change_metric === "entity_percent_unavailable"
                        ? `${selectedChange.entity_price?.symbol ?? "Entity"} price ${selectedChange.entity_price?.extraction_status ?? "missing"}`
                        : selectedChange.change_metric === "meaningful_change"
                          ? "Meaningful change"
                          : `${selectedChange.change_score.toFixed(1)}% content change`}
                  </Badge>
                  {selectedChange.entity_price && (
                    <Badge variant="outline" className="font-mono text-xs">
                      {selectedChange.change_score.toFixed(1)}% webpage change
                    </Badge>
                  )}
                  <span className="text-muted-foreground font-normal">{formatDistanceToNow(selectedChange.detected_at)}</span>
                </span>
              ) : "Select a change to view diff"}
            </CardTitle>
          </CardHeader>
          <CardContent>
            {latestCheckHasNoNewChange && (
              <p className="mb-4 rounded-md border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                The latest check completed successfully and found no new change. Showing the most recent earlier change below.
              </p>
            )}
            {!selectedChange ? (
              <p className="text-sm text-muted-foreground">No change selected.</p>
            ) : diffLoading ? (
              <div className="space-y-2">{Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="h-4 w-full" />)}</div>
            ) : diff ? (
              <DiffViewer diff={diff} />
            ) : null}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}

function DiffViewer({ diff }: { diff: Diff }) {
  const oldLines = (diff.old_content || "").split("\n");
  const newLines = (diff.new_content || "").split("\n");

  // Build a simple line-by-line comparison
  const maxLen = Math.max(oldLines.length, newLines.length);
  const rows = Array.from({ length: Math.min(maxLen, 200) }, (_, i) => ({
    old: oldLines[i] ?? null,
    new: newLines[i] ?? null,
    changed: oldLines[i] !== newLines[i],
  }));

  const changed = rows.filter((r) => r.changed);

  if (changed.length === 0 && diff.structured_changes.length === 0 && !diff.entity_price && !diff.entity_comparison) {
    return <p className="text-sm text-muted-foreground">Content hash changed but no textual diff found.</p>;
  }

  const ec = diff.entity_comparison;

  return (
    <div className="space-y-4">
      {ec && ec.entity_type !== "content" ? (
        <div className="rounded-md border border-border bg-muted/40 p-3 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm font-medium">
              {ec.entity_name} <span className="text-xs text-muted-foreground">({ec.entity_type} · {ec.metric_name})</span>
            </p>
            <div className="flex items-center gap-2">
              <Badge variant="outline" className="font-mono text-xs">
                {ec.extraction_status} · {Math.round((ec.confidence || 0) * 100)}% conf
              </Badge>
              <Badge variant="outline" className="font-mono text-xs">
                Webpage content change: {diff.change_score.toFixed(1)}%
              </Badge>
            </div>
          </div>
          {ec.extraction_status === "success" ? (
            ec.metric_type === "collection" ? (
              <div className="space-y-2 text-xs">
                <div className="flex flex-wrap gap-4">
                  <span>Previous count: <strong className="font-mono">{String(ec.previous_value ?? "—")}</strong></span>
                  <span>Current count: <strong className="font-mono">{String(ec.current_value ?? "—")}</strong></span>
                  <span className="text-emerald-500">+{ec.added_items?.length ?? 0} new</span>
                  <span className="text-red-400">-{ec.removed_items?.length ?? 0} removed</span>
                </div>
                {ec.added_items && ec.added_items.length > 0 && (
                  <div className="rounded bg-background/60 p-2">
                    <p className="font-medium text-emerald-500 mb-1">New items</p>
                    <ul className="list-disc pl-4 space-y-0.5">
                      {ec.added_items.slice(0, 8).map((item) => (
                        <li key={item.id}>{item.title}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            ) : (
              <div className="grid grid-cols-2 gap-3 text-sm md:grid-cols-5">
                <div>
                  <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Previous</p>
                  <p className="font-mono">{ec.previous_value != null ? `${ec.currency === "USD" ? "$" : ""}${ec.previous_value}${ec.unit && ec.currency !== "USD" ? ` ${ec.unit}` : ""}` : "—"}</p>
                </div>
                <div>
                  <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Current</p>
                  <p className="font-mono">{ec.current_value != null ? `${ec.currency === "USD" ? "$" : ""}${ec.current_value}${ec.unit && ec.currency !== "USD" ? ` ${ec.unit}` : ""}` : "—"}</p>
                </div>
                <div>
                  <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Absolute</p>
                  <p className="font-mono">{ec.absolute_change != null ? `${ec.absolute_change >= 0 ? "+" : ""}${ec.absolute_change}` : "—"}</p>
                </div>
                <div>
                  <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Change %</p>
                  <p className={`font-mono ${
                    ec.direction === "increase" ? "text-emerald-500" : ec.direction === "decrease" ? "text-red-400" : "text-muted-foreground"
                  }`}>
                    {ec.percent_change != null ? `${ec.percent_change >= 0 ? "+" : ""}${ec.percent_change.toFixed(2)}%` : "—"}
                  </p>
                </div>
                <div>
                  <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Direction</p>
                  <p className="capitalize">{ec.direction ?? "—"}</p>
                </div>
              </div>
            )
          ) : (
            <div className="rounded border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
              <span className="font-medium capitalize">{ec.extraction_status.replaceAll("_", " ")}: </span>
              {ec.failure_reason || "Entity metric could not be extracted from this snapshot."}
            </div>
          )}
        </div>
      ) : diff.entity_price ? (
        <div className="rounded-md border border-border bg-muted/40 p-3 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm font-medium">
              {diff.entity_price.entity} ({diff.entity_price.symbol}/{diff.entity_price.quote_currency}) Price Tracking
            </p>
            <Badge variant="outline" className="font-mono text-xs">
              Webpage content change: {diff.change_score.toFixed(1)}%
            </Badge>
          </div>
          {diff.entity_price.extraction_status === "extracted" ? (
            <div className="grid grid-cols-2 gap-3 text-sm md:grid-cols-4">
              <div>
                <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Previous Price</p>
                <p className="font-mono">
                  {diff.entity_price.previous_price != null
                    ? `$${diff.entity_price.previous_price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
                    : "—"}
                </p>
              </div>
              <div>
                <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Current Price</p>
                <p className="font-mono">
                  {diff.entity_price.current_price != null
                    ? `$${diff.entity_price.current_price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
                    : "—"}
                </p>
              </div>
              <div>
                <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Price Change %</p>
                <p className={`font-mono ${
                  diff.entity_price.direction === "increase"
                    ? "text-emerald-500"
                    : diff.entity_price.direction === "decrease"
                      ? "text-red-400"
                      : "text-muted-foreground"
                }`}>
                  {diff.entity_price.percent_change != null
                    ? `${diff.entity_price.percent_change >= 0 ? "+" : ""}${diff.entity_price.percent_change.toFixed(2)}%`
                    : "—"}
                </p>
              </div>
              <div>
                <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Direction</p>
                <p className="capitalize">{diff.entity_price.direction ?? "—"}</p>
              </div>
            </div>
          ) : (
            <div className="rounded border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
              <span className="font-medium capitalize">{diff.entity_price.extraction_status.replaceAll("_", " ")}: </span>
              {diff.entity_price.failure_reason || "Bitcoin price could not be extracted from this snapshot."}
            </div>
          )}
        </div>
      ) : null}
      {diff.structured_changes.length > 0 ? (
        <div className="space-y-3">
          <div className="rounded-md bg-muted p-3">
            <p className="text-sm font-medium">Meaningful changes</p>
            <p className="mt-1 text-xs text-muted-foreground">
              Values related to your monitoring request. Page noise is excluded.
            </p>
          </div>
          {diff.structured_changes.map((change, i) => (
            <div key={`${change.name}-${i}`} className="rounded-md border border-border p-3">
              <p className="text-sm font-medium">{change.name}</p>
              <div className="mt-2 grid grid-cols-1 gap-2 text-sm md:grid-cols-2">
                <div>
                  <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Before</p>
                  <p className="mt-1 break-words text-red-300">{change.before}</p>
                </div>
                <div>
                  <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">After</p>
                  <p className="mt-1 break-words text-green-300">{change.after}</p>
                </div>
              </div>
              {change.numeric_change !== undefined && change.numeric_change !== null && (
                <p className="mt-2 text-xs text-muted-foreground">
                  Change: {change.numeric_change > 0 ? "+" : ""}{change.numeric_change}
                  {change.percent_change !== undefined && change.percent_change !== null
                    ? ` (${change.percent_change > 0 ? "+" : ""}${change.percent_change}%)`
                    : ""}
                </p>
              )}
            </div>
          ))}
        </div>
      ) : diff.diff_summary ? (
        <div className="rounded-md bg-muted p-3 text-sm text-muted-foreground whitespace-pre-wrap">
          {diff.diff_summary}
        </div>
      ) : null}

      <details className="rounded-md border border-border">
        <summary className="cursor-pointer px-3 py-2 text-xs text-muted-foreground">
          Technical text diff
        </summary>
        <div className="space-y-3 p-3">
        {changed.slice(0, 50).map((row, i) => (
          <div key={i} className="grid grid-cols-1 gap-2 rounded-md border border-border p-3 md:grid-cols-2">
            <div className="min-w-0">
              <p className="mb-1 text-[10px] font-sans font-medium uppercase tracking-wide text-red-400">Before</p>
              <p className={`whitespace-pre-wrap break-words font-mono text-xs leading-5 ${row.old !== null && row.old !== row.new ? "text-red-300" : "text-muted-foreground"}`}>
                {row.old ?? "—"}
              </p>
            </div>
            <div className="min-w-0">
              <p className="mb-1 text-[10px] font-sans font-medium uppercase tracking-wide text-green-400">After</p>
              <p className={`whitespace-pre-wrap break-words font-mono text-xs leading-5 ${row.new !== null && row.old !== row.new ? "text-green-300" : "text-muted-foreground"}`}>
                {row.new ?? "—"}
              </p>
            </div>
          </div>
        ))}
      </div>
        {changed.length > 50 && (
          <p className="text-xs text-muted-foreground text-center py-2">
            Showing 50 of {changed.length} changed lines
          </p>
        )}
      </details>
    </div>
  );
}
