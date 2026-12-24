"use client";

import { useMemo, useRef } from "react";
import { CheckCircle2 } from "lucide-react";
import type { WorkflowVariableCatalog, WorkflowVariableItem } from "@/lib/types";
import {
  insertVariableToken,
  previewColumnValue,
  validateColumnTemplates,
} from "@/lib/workflowVariables";
import { VariablePickerPopover } from "./VariablePickerPopover";

interface VariableInputFieldProps {
  label: string;
  value: string;
  onChange: (nextValue: string) => void;
  catalog: WorkflowVariableCatalog | null;
  previewContext?: Record<string, unknown> | null;
  loadingCatalog?: boolean;
  placeholder?: string;
  multiline?: boolean;
  rows?: number;
  required?: boolean;
  showPreview?: boolean;
  monospace?: boolean;
}

export function VariableInputField({
  label,
  value,
  onChange,
  catalog,
  previewContext,
  loadingCatalog = false,
  placeholder,
  multiline = false,
  rows = 3,
  required = false,
  showPreview = true,
  monospace = false,
}: VariableInputFieldProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const errors = useMemo(
    () => validateColumnTemplates(value, catalog),
    [value, catalog],
  );
  const preview = useMemo(
    () => previewColumnValue(value, previewContext, catalog),
    [value, previewContext, catalog],
  );
  const hasTemplate = /\{\{/.test(value);

  const handleSelect = (item: WorkflowVariableItem) => {
    const el = multiline ? textareaRef.current : inputRef.current;
    onChange(
      insertVariableToken(
        value,
        item.token,
        el?.selectionStart,
        el?.selectionEnd,
      ),
    );
  };

  const controlClass = `flex-1 min-w-0 rounded border bg-background px-2 py-1.5 text-[11px] ${
    monospace ? "font-mono" : ""
  } ${errors.length > 0 ? "border-destructive/60" : "border-input"}`;

  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between gap-2">
        <label className="font-medium text-[11px]">
          {label}
          {required && <span className="text-destructive ml-0.5">*</span>}
        </label>
        <div className="flex items-center gap-1.5">
          {hasTemplate && errors.length === 0 && preview.ok && (
            <span className="inline-flex items-center gap-0.5 text-[10px] text-emerald-700 dark:text-emerald-400">
              <CheckCircle2 className="h-2.5 w-2.5" />
              Valid
            </span>
          )}
          <VariablePickerPopover
            catalog={catalog}
            previewContext={previewContext}
            loading={loadingCatalog}
            onSelect={handleSelect}
          />
        </div>
      </div>

      {multiline ? (
        <textarea
          ref={textareaRef}
          rows={rows}
          className={`w-full ${controlClass}`}
          value={value}
          placeholder={placeholder}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : (
        <input
          ref={inputRef}
          type="text"
          className={`w-full ${controlClass}`}
          value={value}
          placeholder={placeholder}
          onChange={(e) => onChange(e.target.value)}
        />
      )}

      {errors.length > 0 && (
        <div className="text-[10px] text-destructive space-y-0.5">
          {errors.map((err) => (
            <div key={err}>• {err}</div>
          ))}
        </div>
      )}

      {showPreview && value && hasTemplate && (
        <div className="rounded bg-muted/60 px-2 py-1 text-[10px]">
          <span className="text-muted-foreground">Preview: </span>
          <span
            className={
              preview.unavailable
                ? "text-muted-foreground italic break-all"
                : preview.ok
                  ? "text-foreground break-all"
                  : "text-amber-700 dark:text-amber-400 break-all"
            }
          >
            {preview.previewText}
          </span>
        </div>
      )}
    </div>
  );
}
