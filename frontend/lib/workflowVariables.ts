import type { WorkflowVariableCatalog, WorkflowVariableItem } from "./types";

const MUSTACHE_CAPTURE_RE = /\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}/g;
const ANY_MUSTACHE_RE = /\{\{.*?\}\}/g;
const UNCLOSED_OPEN_RE = /\{\{(?![^}]*\}\})/;
const VALID_PATH_RE = /^[a-zA-Z0-9_.]+$/;

export interface TemplatePreviewResult {
  ok: boolean;
  unavailable: boolean;
  previewText: string;
  unresolved: string[];
  validationErrors: string[];
}

export function resolveContextPath(
  context: Record<string, unknown> | null | undefined,
  path: string,
  aliases: Record<string, string> = {},
): { found: boolean; value: unknown } {
  if (!context || typeof context !== "object") {
    return { found: false, value: undefined };
  }

  const walk = (targetPath: string): { found: boolean; value: unknown } => {
    let current: unknown = context;
    for (const part of targetPath.split(".")) {
      if (
        current !== null &&
        typeof current === "object" &&
        !Array.isArray(current) &&
        Object.prototype.hasOwnProperty.call(current, part)
      ) {
        current = (current as Record<string, unknown>)[part];
      } else {
        return { found: false, value: undefined };
      }
    }
    if (current === null || current === undefined) {
      return { found: false, value: undefined };
    }
    return { found: true, value: current };
  };

  const direct = walk(path);
  if (direct.found) return direct;

  const aliasTarget = aliases[path];
  if (aliasTarget) {
    return walk(aliasTarget);
  }
  return { found: false, value: undefined };
}

export function validateColumnTemplates(
  text: string,
  catalog: WorkflowVariableCatalog | null | undefined,
): string[] {
  if (!text) return [];
  const errors: string[] = [];

  if (UNCLOSED_OPEN_RE.test(text)) {
    errors.push("Unclosed '{{' expression; wrap variables as {{path}}.");
    return errors;
  }

  const validPaths = new Set((catalog?.variables ?? []).map((v) => v.path));
  const aliases = catalog?.aliases ?? {};

  const matches = text.match(ANY_MUSTACHE_RE) ?? [];
  for (const raw of matches) {
    const inner = raw.slice(2, -2).trim();
    if (!inner || !VALID_PATH_RE.test(inner)) {
      errors.push(`Invalid variable syntax ${raw}; expected {{path.to.field}}.`);
      continue;
    }
    if (catalog) {
      const canonical = aliases[inner] ?? inner;
      if (!validPaths.has(canonical)) {
        errors.push(
          `Unknown or unavailable variable ${raw}. Select a variable from the picker or connect an upstream node.`,
        );
      }
    }
  }

  return errors;
}

export function previewColumnValue(
  text: string,
  context: Record<string, unknown> | null | undefined,
  catalog: WorkflowVariableCatalog | null | undefined,
): TemplatePreviewResult {
  const validationErrors = validateColumnTemplates(text, catalog);
  const aliases = catalog?.aliases ?? {};
  const unresolved: string[] = [];

  if (validationErrors.length > 0 && !MUSTACHE_CAPTURE_RE.test(text)) {
    return {
      ok: false,
      unavailable: false,
      previewText: text,
      unresolved: [],
      validationErrors,
    };
  }
  MUSTACHE_CAPTURE_RE.lastIndex = 0;

  if (!context || !catalog) {
    const hasVars = MUSTACHE_CAPTURE_RE.test(text);
    MUSTACHE_CAPTURE_RE.lastIndex = 0;
    if (hasVars) {
      return {
        ok: false,
        unavailable: true,
        previewText: "Preview unavailable (variable catalog offline)",
        unresolved: [],
        validationErrors,
      };
    }
    return {
      ok: validationErrors.length === 0,
      unavailable: false,
      previewText: text,
      unresolved: [],
      validationErrors,
    };
  }

  const previewText = text.replace(MUSTACHE_CAPTURE_RE, (fullMatch, varPath: string) => {
    const resolved = resolveContextPath(context, varPath, aliases);
    if (!resolved.found) {
      unresolved.push(varPath);
      return `[unresolved: {{${varPath}}}]`;
    }
    if (typeof resolved.value === "object") {
      return JSON.stringify(resolved.value);
    }
    return String(resolved.value);
  });

  return {
    ok: validationErrors.length === 0 && unresolved.length === 0,
    unavailable: false,
    previewText,
    unresolved,
    validationErrors,
  };
}

export function insertVariableToken(
  currentValue: string,
  token: string,
  selectionStart?: number | null,
  selectionEnd?: number | null,
): string {
  if (!currentValue.trim()) {
    return token;
  }
  if (
    typeof selectionStart === "number" &&
    typeof selectionEnd === "number" &&
    selectionStart >= 0 &&
    selectionEnd >= selectionStart &&
    selectionEnd <= currentValue.length
  ) {
    return (
      currentValue.slice(0, selectionStart) +
      token +
      currentValue.slice(selectionEnd)
    );
  }
  const needsSpace = currentValue.length > 0 && !/\s$/.test(currentValue);
  return needsSpace ? `${currentValue} ${token}` : `${currentValue}${token}`;
}

export function filterAndGroupVariables(
  variables: WorkflowVariableItem[],
  query: string,
  categoryOrder: string[] = [
    "Site",
    "Change",
    "Analysis",
    "Workflow",
    "Previous Node Outputs",
  ],
): { category: string; items: WorkflowVariableItem[] }[] {
  const q = query.trim().toLowerCase();
  const filtered = !q
    ? variables
    : variables.filter(
        (v) =>
          v.label.toLowerCase().includes(q) ||
          v.path.toLowerCase().includes(q) ||
          v.category.toLowerCase().includes(q) ||
          (v.group?.toLowerCase().includes(q) ?? false) ||
          v.description.toLowerCase().includes(q),
      );

  const grouped = new Map<string, WorkflowVariableItem[]>();
  for (const item of filtered) {
    const bucket = grouped.get(item.category) ?? [];
    bucket.push(item);
    grouped.set(item.category, bucket);
  }

  const ordered: { category: string; items: WorkflowVariableItem[] }[] = [];
  for (const cat of categoryOrder) {
    const items = grouped.get(cat);
    if (items && items.length > 0) {
      ordered.push({ category: cat, items });
      grouped.delete(cat);
    }
  }
  for (const [cat, items] of grouped.entries()) {
    if (items.length > 0) {
      ordered.push({ category: cat, items });
    }
  }
  return ordered;
}
