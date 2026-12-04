"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";
import type { AdminSite, AdminUser } from "@/lib/types";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";

export default function AdminPage() {
  const router = useRouter();
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [sites, setSites] = useState<AdminSite[]>([]);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const [userRows, siteRows] = await Promise.all([
        api.listAdminUsers(),
        api.listAdminSites(),
      ]);
      setUsers(userRows);
      setSites(siteRows);
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : "Unable to load admin data";
      if (message.includes("Administrator")) router.replace("/overview");
      else setError(message);
    }
  }, [router]);

  useEffect(() => { load(); }, [load]);

  async function removeUser(user: AdminUser) {
    if (!confirm(`Delete ${user.email} and all of their monitors and history?`)) return;
    await api.deleteAdminUser(user.id);
    await load();
  }

  async function removeSite(site: AdminSite) {
    if (!confirm(`Delete this monitor and its history?\n\n${site.instruction}`)) return;
    await api.deleteAdminSite(site.id);
    await load();
  }

  return (
    <div className="p-6 space-y-6">
      <div>
        <h1 className="text-xl font-semibold">Admin cleanup</h1>
        <p className="text-sm text-muted-foreground">
          Remove forgotten test accounts or individual schedules. Deleting a monitor also removes its snapshots and history.
        </p>
      </div>
      {error && <p className="rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">{error}</p>}

      <Card>
        <CardHeader><CardTitle className="text-base">Accounts</CardTitle></CardHeader>
        <CardContent className="space-y-2">
          {users.map((user) => (
            <div key={user.id} className="flex items-center justify-between gap-4 rounded-md border p-3">
              <div className="min-w-0">
                <p className="truncate text-sm font-medium">{user.email}</p>
                <p className="text-xs text-muted-foreground">
                  ID {user.id} · {user.role} · {user.site_count} monitor{user.site_count === 1 ? "" : "s"}
                </p>
              </div>
              <Button variant="destructive" size="sm" onClick={() => removeUser(user)}>
                Delete account
              </Button>
            </div>
          ))}
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle className="text-base">All schedules</CardTitle></CardHeader>
        <CardContent className="space-y-2">
          {sites.map((site) => (
            <div key={site.id} className="flex items-center justify-between gap-4 rounded-md border p-3">
              <div className="min-w-0">
                <p className="truncate text-sm font-medium">{site.instruction}</p>
                <p className="text-xs text-muted-foreground">
                  Site ID {site.id} · {site.user_email} · {site.schedule_cron} · {site.active ? "active" : "paused"}
                </p>
              </div>
              <Button variant="destructive" size="sm" onClick={() => removeSite(site)}>Delete monitor</Button>
            </div>
          ))}
          {sites.length === 0 && <p className="text-sm text-muted-foreground">No monitors found.</p>}
        </CardContent>
      </Card>
    </div>
  );
}
