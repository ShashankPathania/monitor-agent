"use client";

import { useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import type {
  UserIntegration,
  WorkflowDefinitionJson,
  WorkflowVariableCatalog,
} from "@/lib/types";

export function useWorkflowVariableCatalog(
  workflowId?: number,
  definition?: WorkflowDefinitionJson,
  currentNodeId?: string,
  providerFilter?: string | string[],
) {
  const [accounts, setAccounts] = useState<UserIntegration[]>([]);
  const [loadingAccounts, setLoadingAccounts] = useState(true);
  const [accountsError, setAccountsError] = useState<string | null>(null);

  const [catalog, setCatalog] = useState<WorkflowVariableCatalog | null>(null);
  const [loadingCatalog, setLoadingCatalog] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [previewSource, setPreviewSource] = useState<"sample" | "latest_run">(
    "sample",
  );

  const filterKey = Array.isArray(providerFilter)
    ? providerFilter.join(",")
    : (providerFilter ?? "");

  useEffect(() => {
    let active = true;
    setLoadingAccounts(true);
    setAccountsError(null);
    api
      .listUserIntegrations()
      .then((list) => {
        if (!active) return;
        const allowed = filterKey ? filterKey.split(",") : null;
        setAccounts(
          allowed ? list.filter((c) => allowed.includes(c.provider)) : list,
        );
      })
      .catch((err) => {
        if (!active) return;
        setAccountsError(
          err instanceof Error
            ? err.message
            : "Failed to load connected accounts",
        );
      })
      .finally(() => {
        if (active) setLoadingAccounts(false);
      });
    return () => {
      active = false;
    };
  }, [filterKey]);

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
          err instanceof Error
            ? err.message
            : "Failed to load workflow variables",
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

  const activePreviewContext = useMemo(() => {
    if (!catalog) return null;
    if (previewSource === "latest_run" && catalog.latest_run_context) {
      return catalog.latest_run_context;
    }
    return catalog.sample_context;
  }, [catalog, previewSource]);

  return {
    accounts,
    loadingAccounts,
    accountsError,
    catalog,
    loadingCatalog,
    catalogError,
    activePreviewContext,
    previewSource,
    setPreviewSource,
  };
}
