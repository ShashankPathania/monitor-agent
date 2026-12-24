"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  Plus,
  Trash2,
  GitBranch,
  Power,
  Sparkles,
  FolderSearch,
} from "lucide-react";
import { api } from "@/lib/api";
import type {
  Site,
  UserIntegration,
  Workflow,
  WorkflowDefinitionJson,
  WorkflowTemplate,
} from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { GoogleSheetsBrowserDialog } from "@/components/integrations/GoogleSheetsBrowserDialog";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
} from "@/components/ui/dialog";

export default function WorkflowsPage() {
  const router = useRouter();
  const [workflows, setWorkflows] = useState<Workflow[]>([]);
  const [sites, setSites] = useState<Site[]>([]);
  const [templates, setTemplates] = useState<WorkflowTemplate[]>([]);
  const [googleAccounts, setGoogleAccounts] = useState<UserIntegration[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [siteId, setSiteId] = useState<string>("");
  const [saving, setSaving] = useState(false);

  const [templateOpen, setTemplateOpen] = useState(false);
  const [selectedTemplateId, setSelectedTemplateId] = useState<string>("");
  const [templateName, setTemplateName] = useState("");
  const [templateSiteId, setTemplateSiteId] = useState<string>("");
  const [templateIntegId, setTemplateIntegId] = useState<string>("");
  const [templateSpreadsheetId, setTemplateSpreadsheetId] = useState("");
  const [templateSpreadsheetName, setTemplateSpreadsheetName] = useState("");
  const [templateWorksheetName, setTemplateWorksheetName] = useState("");
  const [templateBrowserOpen, setTemplateBrowserOpen] = useState(false);
  const [creatingTemplate, setCreatingTemplate] = useState(false);

  const [deleteTarget, setDeleteTarget] = useState<Workflow | null>(null);

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const [wfList, siteList, tplList, integList] = await Promise.all([
        api.listWorkflows(),
        api.listSites(),
        api.listWorkflowTemplates().catch(() => [] as WorkflowTemplate[]),
        api.listUserIntegrations().catch(() => [] as UserIntegration[]),
      ]);
      setWorkflows(wfList);
      setSites(siteList);
      setTemplates(tplList);
      setGoogleAccounts(integList.filter((i) => i.provider === "google_sheets"));
      if (tplList.length > 0 && !selectedTemplateId) {
        setSelectedTemplateId(tplList[0].id);
        setTemplateName(tplList[0].name);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load workflows");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
  }, []);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    setSaving(true);
    setError(null);
    try {
      await api.createWorkflow({
        name: name.trim(),
        description: description.trim() || undefined,
        site_id: siteId ? Number(siteId) : null,
      });
      setName("");
      setDescription("");
      setSiteId("");
      setCreateOpen(false);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create workflow");
    } finally {
      setSaving(false);
    }
  }

  async function toggleEnabled(wf: Workflow) {
    try {
      const updated = await api.updateWorkflow(wf.id, { enabled: !wf.enabled });
      setWorkflows((prev) => prev.map((item) => (item.id === wf.id ? updated : item)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update workflow");
    }
  }

  async function confirmDelete() {
    if (!deleteTarget) return;
    try {
      await api.deleteWorkflow(deleteTarget.id);
      setWorkflows((prev) => prev.filter((item) => item.id !== deleteTarget.id));
      setDeleteTarget(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete workflow");
    }
  }

  async function handleCreateFromTemplate(e: React.FormEvent) {
    e.preventDefault();
    const tpl = templates.find((t) => t.id === selectedTemplateId) ?? templates[0];
    if (!tpl || !templateName.trim()) return;
    setCreatingTemplate(true);
    setError(null);
    try {
      const parsedSiteId = templateSiteId ? Number(templateSiteId) : null;
      const parsedIntegId = templateIntegId ? Number(templateIntegId) : null;
      const def: WorkflowDefinitionJson = {
        ...tpl.definition,
        name: templateName.trim(),
        trigger: {
          ...tpl.definition.trigger,
          site_id: parsedSiteId,
        },
        nodes: tpl.definition.nodes.map((n) => {
          if (n.type === "action" && n.handler === "google_sheets") {
            const nextPayload: Record<string, unknown> = {
              ...(n.payload_template ?? {}),
            };
            if (parsedIntegId) nextPayload.integration_id = parsedIntegId;
            if (templateSpreadsheetId) nextPayload.spreadsheet_id = templateSpreadsheetId;
            if (templateSpreadsheetName) {
              nextPayload.spreadsheet_name = templateSpreadsheetName;
            }
            if (templateWorksheetName) nextPayload.worksheet_name = templateWorksheetName;
            return { ...n, payload_template: nextPayload };
          }
          return n;
        }),
      };
      const created = await api.createWorkflow({
        name: templateName.trim(),
        description: tpl.description,
        site_id: parsedSiteId,
        definition: def,
      });
      setTemplateOpen(false);
      router.push(`/workflows/${created.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create template workflow");
    } finally {
      setCreatingTemplate(false);
    }
  }

  const siteMap = new Map(sites.map((s) => [s.id, s]));
  const selectedGoogleAccount =
    googleAccounts.find((a) => String(a.id) === templateIntegId) ?? null;

  return (
    <div className="p-6 max-w-6xl mx-auto space-y-6">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Workflows</h1>
          <p className="text-sm text-muted-foreground">
            Automate multi-step actions when monitored websites change.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {templates.length > 0 && (
            <Button
              variant="outline"
              onClick={() => {
                const tpl = templates[0];
                setSelectedTemplateId(tpl.id);
                setTemplateName(tpl.name);
                setTemplateOpen(true);
              }}
            >
              <Sparkles className="h-4 w-4 mr-1.5 text-purple-600 dark:text-purple-400" />
              Use Intelligence Template
            </Button>
          )}
          <Button onClick={() => setCreateOpen(true)}>
            <Plus className="h-4 w-4 mr-1.5" />
            New Workflow
          </Button>
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-destructive/40 bg-destructive/10 px-4 py-3 text-sm text-destructive">
          {error}
        </div>
      )}

      {loading ? (
        <div className="text-sm text-muted-foreground py-12 text-center">
          Loading workflows...
        </div>
      ) : workflows.length === 0 ? (
        <Card>
          <CardContent className="py-12 text-center space-y-3">
            <GitBranch className="h-8 w-8 mx-auto text-muted-foreground" />
            <p className="text-sm font-medium">No workflows yet</p>
            <p className="text-xs text-muted-foreground">
              Create your first workflow to automate alerts, approvals, and AI analysis.
            </p>
            <div className="flex items-center justify-center gap-2">
              {templates.length > 0 && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    const tpl = templates[0];
                    setSelectedTemplateId(tpl.id);
                    setTemplateName(tpl.name);
                    setTemplateOpen(true);
                  }}
                >
                  <Sparkles className="h-3.5 w-3.5 mr-1.5" />
                  Use Intelligence Template
                </Button>
              )}
              <Button size="sm" onClick={() => setCreateOpen(true)}>
                Create Workflow
              </Button>
            </div>
          </CardContent>
        </Card>
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {workflows.map((wf) => {
            const linkedSite = wf.site_id ? siteMap.get(wf.site_id) : null;
            return (
              <Card key={wf.id}>
                <CardHeader className="pb-2 flex flex-row items-start justify-between gap-2">
                  <div className="space-y-1 min-w-0">
                    <CardTitle className="text-base truncate">{wf.name}</CardTitle>
                    {wf.description && (
                      <p className="text-xs text-muted-foreground line-clamp-2">
                        {wf.description}
                      </p>
                    )}
                  </div>
                  <Badge variant={wf.enabled ? "default" : "secondary"}>
                    {wf.enabled ? "Enabled" : "Disabled"}
                  </Badge>
                </CardHeader>
                <CardContent className="space-y-3 text-xs text-muted-foreground">
                  <div className="flex flex-wrap gap-x-4 gap-y-1">
                    <span>
                      Site:{" "}
                      <strong className="text-foreground font-medium">
                        {linkedSite ? linkedSite.url || linkedSite.instruction : "Manual / Unlinked"}
                      </strong>
                    </span>
                    <span>
                      Published version:{" "}
                      <strong className="text-foreground font-medium">
                        {wf.current_version_id ? `#${wf.current_version_id}` : "None"}
                      </strong>
                    </span>
                  </div>
                  <div className="flex items-center justify-between pt-2 border-t border-border">
                    <span>
                      Updated:{" "}
                      {wf.updated_at
                        ? new Date(wf.updated_at).toLocaleString()
                        : "—"}
                    </span>
                    <div className="flex items-center gap-1.5">
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => toggleEnabled(wf)}
                        title={wf.enabled ? "Disable" : "Enable"}
                      >
                        <Power className="h-3.5 w-3.5 mr-1" />
                        {wf.enabled ? "Disable" : "Enable"}
                      </Button>
                      <Link href={`/workflows/${wf.id}`}>
                        <Button size="sm">Open Builder</Button>
                      </Link>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => setDeleteTarget(wf)}
                        title="Delete workflow"
                      >
                        <Trash2 className="h-3.5 w-3.5 text-destructive" />
                      </Button>
                    </div>
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}

      {/* Create Dialog */}
      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Create Workflow</DialogTitle>
          </DialogHeader>
          <form onSubmit={handleCreate} className="space-y-4">
            <div className="space-y-1.5">
              <label className="text-xs font-medium">Name</label>
              <input
                className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Competitor Price Alert"
                required
              />
            </div>
            <div className="space-y-1.5">
              <label className="text-xs font-medium">Description</label>
              <input
                className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="Notify Slack when pricing changes"
              />
            </div>
            <div className="space-y-1.5">
              <label className="text-xs font-medium">Monitored Site (optional)</label>
              <select
                className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                value={siteId}
                onChange={(e) => setSiteId(e.target.value)}
              >
                <option value="">None (manual trigger)</option>
                {sites.map((s) => (
                  <option key={s.id} value={String(s.id)}>
                    {s.url || s.instruction.slice(0, 50)}
                  </option>
                ))}
              </select>
            </div>
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                onClick={() => setCreateOpen(false)}
              >
                Cancel
              </Button>
              <Button type="submit" disabled={saving}>
                {saving ? "Creating..." : "Create"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* Delete Confirmation Dialog */}
      <Dialog open={!!deleteTarget} onOpenChange={(o) => !o && setDeleteTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete Workflow</DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">
            Are you sure you want to delete <strong>{deleteTarget?.name}</strong>? This
            action cannot be undone.
          </p>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDeleteTarget(null)}>
              Cancel
            </Button>
            <Button variant="destructive" onClick={confirmDelete}>
              Delete
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Template Dialog */}
      <Dialog open={templateOpen} onOpenChange={setTemplateOpen}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-purple-600 dark:text-purple-400" />
              Create Workflow from Template
            </DialogTitle>
          </DialogHeader>
          <form onSubmit={handleCreateFromTemplate} className="space-y-4">
            {templates.length > 1 && (
              <div className="space-y-1.5">
                <label className="text-xs font-medium">Template</label>
                <select
                  className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                  value={selectedTemplateId}
                  onChange={(e) => {
                    const nextId = e.target.value;
                    setSelectedTemplateId(nextId);
                    const found = templates.find((t) => t.id === nextId);
                    if (found) setTemplateName(found.name);
                  }}
                >
                  {templates.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                    </option>
                  ))}
                </select>
              </div>
            )}
            <p className="text-xs text-muted-foreground">
              {(templates.find((t) => t.id === selectedTemplateId) ?? templates[0])
                ?.description}
            </p>
            <div className="space-y-1.5">
              <label className="text-xs font-medium">Workflow Name</label>
              <input
                className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                value={templateName}
                onChange={(e) => setTemplateName(e.target.value)}
                required
              />
            </div>
            <div className="space-y-1.5">
              <label className="text-xs font-medium">Monitored Site</label>
              <select
                className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                value={templateSiteId}
                onChange={(e) => setTemplateSiteId(e.target.value)}
              >
                <option value="">Select later (or trigger via manual test input)</option>
                {sites.map((s) => (
                  <option key={s.id} value={String(s.id)}>
                    {s.url || s.instruction.slice(0, 60)}
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-2 rounded-md border bg-muted/20 p-3">
              <label className="text-xs font-medium block">
                Google Sheets Target (optional — can also be set in Builder)
              </label>
              {googleAccounts.length === 0 ? (
                <p className="text-xs text-muted-foreground">
                  No Google account connected yet.{" "}
                  <Link href="/integrations" className="underline font-medium">
                    Connect Google in Integrations
                  </Link>{" "}
                  or configure it later in the builder.
                </p>
              ) : (
                <>
                  <select
                    className="w-full rounded-md border border-input bg-background px-2.5 py-1.5 text-xs"
                    value={templateIntegId}
                    onChange={(e) => {
                      setTemplateIntegId(e.target.value);
                      setTemplateSpreadsheetId("");
                      setTemplateSpreadsheetName("");
                      setTemplateWorksheetName("");
                    }}
                  >
                    <option value="">Select connected Google account...</option>
                    {googleAccounts.map((acc) => (
                      <option key={acc.id} value={String(acc.id)}>
                        {acc.display_name} ({acc.status})
                      </option>
                    ))}
                  </select>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="w-full"
                    disabled={
                      !selectedGoogleAccount ||
                      selectedGoogleAccount.status !== "connected"
                    }
                    onClick={() => setTemplateBrowserOpen(true)}
                  >
                    <FolderSearch className="mr-1.5 h-3.5 w-3.5" />
                    Browse Spreadsheets & Worksheets
                  </Button>
                  {templateSpreadsheetId && templateWorksheetName && (
                    <div className="rounded border bg-background px-2.5 py-1.5 text-[11px]">
                      <div>
                        <span className="text-muted-foreground">Spreadsheet: </span>
                        <span className="font-medium">
                          {templateSpreadsheetName || templateSpreadsheetId}
                        </span>
                      </div>
                      <div>
                        <span className="text-muted-foreground">Worksheet: </span>
                        <span className="font-medium">{templateWorksheetName}</span>
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                onClick={() => setTemplateOpen(false)}
              >
                Cancel
              </Button>
              <Button type="submit" disabled={creatingTemplate}>
                {creatingTemplate ? "Creating..." : "Create & Open Builder"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {templateBrowserOpen && selectedGoogleAccount && (
        <GoogleSheetsBrowserDialog
          integration={selectedGoogleAccount}
          onClose={() => setTemplateBrowserOpen(false)}
          onSelect={({ spreadsheetId: sid, spreadsheetName: sname, worksheetName: wname }) => {
            setTemplateSpreadsheetId(sid);
            setTemplateSpreadsheetName(sname);
            setTemplateWorksheetName(wname);
          }}
        />
      )}
    </div>
  );
}
