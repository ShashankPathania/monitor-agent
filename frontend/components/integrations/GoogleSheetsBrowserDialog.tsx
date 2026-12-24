"use client";

import { useCallback, useEffect, useState } from "react";
import { FileSpreadsheet, Loader2, Search, Table2, X } from "lucide-react";
import { api } from "@/lib/api";
import type {
  GoogleSpreadsheetItem,
  GoogleWorksheetItem,
  UserIntegration,
} from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";

interface GoogleSheetsBrowserDialogProps {
  integration: UserIntegration;
  onClose: () => void;
  onSelect?: (selection: {
    spreadsheetId: string;
    spreadsheetName: string;
    worksheetName: string;
  }) => void;
}

export function GoogleSheetsBrowserDialog({
  integration,
  onClose,
  onSelect,
}: GoogleSheetsBrowserDialogProps) {
  const [query, setQuery] = useState("");
  const [spreadsheets, setSpreadsheets] = useState<GoogleSpreadsheetItem[]>([]);
  const [nextPageToken, setNextPageToken] = useState<string | null>(null);
  const [loadingSheets, setLoadingSheets] = useState(false);
  const [sheetsError, setSheetsError] = useState<string | null>(null);

  const [selectedSpreadsheet, setSelectedSpreadsheet] =
    useState<GoogleSpreadsheetItem | null>(null);
  const [worksheets, setWorksheets] = useState<GoogleWorksheetItem[]>([]);
  const [loadingWorksheets, setLoadingWorksheets] = useState(false);
  const [worksheetsError, setWorksheetsError] = useState<string | null>(null);
  const [selectedWorksheet, setSelectedWorksheet] =
    useState<GoogleWorksheetItem | null>(null);

  const fetchSpreadsheets = useCallback(
    async (pageToken?: string, append = false) => {
      setLoadingSheets(true);
      setSheetsError(null);
      try {
        const res = await api.listIntegrationResources<GoogleSpreadsheetItem>(
          integration.id,
          {
            resource_type: "spreadsheets",
            query: query.trim() || undefined,
            page_token: pageToken,
            page_size: 25,
          },
        );
        setSpreadsheets((prev) => (append ? [...prev, ...res.items] : res.items));
        setNextPageToken(res.next_page_token);
      } catch (err) {
        setSheetsError(
          err instanceof Error
            ? err.message
            : "Failed to load spreadsheets. Ensure Drive discovery scope is authorized.",
        );
      } finally {
        setLoadingSheets(false);
      }
    },
    [integration.id, query],
  );

  useEffect(() => {
    void fetchSpreadsheets();
  }, [fetchSpreadsheets]);

  const handleSelectSpreadsheet = async (sheet: GoogleSpreadsheetItem) => {
    setSelectedSpreadsheet(sheet);
    setSelectedWorksheet(null);
    setWorksheets([]);
    setLoadingWorksheets(true);
    setWorksheetsError(null);
    try {
      const res = await api.listIntegrationResources<GoogleWorksheetItem>(
        integration.id,
        {
          resource_type: "worksheets",
          parent_id: sheet.id,
        },
      );
      setWorksheets(res.items);
    } catch (err) {
      setWorksheetsError(
        err instanceof Error ? err.message : "Failed to load worksheets",
      );
    } finally {
      setLoadingWorksheets(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
      <div className="flex max-h-[85vh] w-full max-w-3xl flex-col rounded-lg border bg-background shadow-lg">
        <div className="flex items-center justify-between border-b px-5 py-4">
          <div className="flex items-center gap-2">
            <FileSpreadsheet className="h-5 w-5 text-emerald-600" />
            <div>
              <h3 className="text-base font-semibold">Browse Google Spreadsheets</h3>
              <p className="text-xs text-muted-foreground">{integration.display_name}</p>
            </div>
          </div>
          <Button variant="ghost" size="sm" onClick={onClose}>
            <X className="h-4 w-4" />
          </Button>
        </div>

        <div className="grid flex-1 grid-cols-1 divide-y overflow-hidden md:grid-cols-2 md:divide-x md:divide-y-0">
          {/* Left: Spreadsheets */}
          <div className="flex flex-col overflow-hidden p-4">
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void fetchSpreadsheets();
              }}
              className="mb-3 flex gap-2"
            >
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search spreadsheets..."
                className="flex-1 rounded-md border bg-background px-3 py-1.5 text-sm"
              />
              <Button type="submit" size="sm" variant="outline" disabled={loadingSheets}>
                <Search className="h-3.5 w-3.5" />
              </Button>
            </form>

            {sheetsError && (
              <div className="mb-3 rounded-md border border-destructive/40 bg-destructive/10 p-2.5 text-xs text-destructive">
                {sheetsError}
              </div>
            )}

            <div className="flex-1 space-y-1.5 overflow-y-auto pr-1">
              {loadingSheets && spreadsheets.length === 0 ? (
                <div className="flex items-center justify-center py-8 text-sm text-muted-foreground">
                  <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                  Loading spreadsheets...
                </div>
              ) : spreadsheets.length === 0 ? (
                <p className="py-8 text-center text-sm text-muted-foreground">
                  No spreadsheets found.
                </p>
              ) : (
                spreadsheets.map((sheet) => (
                  <button
                    key={sheet.id}
                    type="button"
                    onClick={() => void handleSelectSpreadsheet(sheet)}
                    className={`flex w-full items-center justify-between rounded-md border px-3 py-2 text-left text-sm transition ${
                      selectedSpreadsheet?.id === sheet.id
                        ? "border-primary bg-primary/5 font-medium"
                        : "hover:bg-muted/50"
                    }`}
                  >
                    <span className="truncate">{sheet.name}</span>
                  </button>
                ))
              )}
              {nextPageToken && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="mt-2 w-full"
                  disabled={loadingSheets}
                  onClick={() => void fetchSpreadsheets(nextPageToken, true)}
                >
                  {loadingSheets ? "Loading..." : "Load more"}
                </Button>
              )}
            </div>
          </div>

          {/* Right: Worksheets */}
          <div className="flex flex-col overflow-hidden p-4">
            <h4 className="mb-3 flex items-center gap-1.5 text-sm font-medium">
              <Table2 className="h-4 w-4 text-muted-foreground" />
              Worksheets
            </h4>
            {!selectedSpreadsheet ? (
              <p className="py-8 text-center text-sm text-muted-foreground">
                Select a spreadsheet to view its worksheets.
              </p>
            ) : loadingWorksheets ? (
              <div className="flex items-center justify-center py-8 text-sm text-muted-foreground">
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                Loading worksheets...
              </div>
            ) : worksheetsError ? (
              <div className="rounded-md border border-destructive/40 bg-destructive/10 p-2.5 text-xs text-destructive">
                {worksheetsError}
              </div>
            ) : worksheets.length === 0 ? (
              <p className="py-8 text-center text-sm text-muted-foreground">
                No worksheets found.
              </p>
            ) : (
              <div className="flex-1 space-y-1.5 overflow-y-auto pr-1">
                {worksheets.map((ws) => (
                  <button
                    key={ws.sheet_id ?? ws.title}
                    type="button"
                    onClick={() => setSelectedWorksheet(ws)}
                    className={`flex w-full items-center justify-between rounded-md border px-3 py-2 text-left text-sm transition ${
                      selectedWorksheet?.title === ws.title
                        ? "border-primary bg-primary/5 font-medium"
                        : "hover:bg-muted/50"
                    }`}
                  >
                    <span className="truncate">{ws.title}</span>
                    {ws.row_count != null && ws.column_count != null && (
                      <Badge variant="outline" className="text-[11px]">
                        {ws.row_count} × {ws.column_count}
                      </Badge>
                    )}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="flex items-center justify-between border-t px-5 py-3 text-xs text-muted-foreground">
          <div>
            {selectedSpreadsheet && selectedWorksheet ? (
              <span>
                Selected:{" "}
                <strong className="text-foreground">
                  {selectedSpreadsheet.name} / {selectedWorksheet.title}
                </strong>
              </span>
            ) : (
              <span>Select a spreadsheet and worksheet to inspect.</span>
            )}
          </div>
          <div className="flex items-center gap-2">
            {onSelect && (
              <Button
                size="sm"
                disabled={!selectedSpreadsheet || !selectedWorksheet}
                onClick={() => {
                  if (selectedSpreadsheet && selectedWorksheet) {
                    onSelect({
                      spreadsheetId: selectedSpreadsheet.id,
                      spreadsheetName: selectedSpreadsheet.name,
                      worksheetName: selectedWorksheet.title,
                    });
                    onClose();
                  }
                }}
              >
                Use Selected Worksheet
              </Button>
            )}
            <Button size="sm" variant="outline" onClick={onClose}>
              Close
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
