"use client";

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { Braces, ChevronDown, Search, Sparkles, X } from "lucide-react";
import type { WorkflowVariableCatalog, WorkflowVariableItem } from "@/lib/types";
import {
  filterAndGroupVariables,
  resolveContextPath,
} from "@/lib/workflowVariables";
import { Button } from "@/components/ui/button";

interface VariablePickerPopoverProps {
  catalog: WorkflowVariableCatalog | null;
  previewContext?: Record<string, unknown> | null;
  loading?: boolean;
  onSelect: (item: WorkflowVariableItem) => void;
}

interface PanelPosition {
  left: number;
  top?: number;
  bottom?: number;
  width: number;
  maxHeight: number;
  placement: "top" | "bottom";
}

const VIEWPORT_MARGIN = 12;
const TRIGGER_GAP = 6;
const MIN_BELOW_SPACE = 260;
const TARGET_WIDTH = 392;
const MAX_PANEL_HEIGHT = 440;

export function VariablePickerPopover({
  catalog,
  previewContext,
  loading = false,
  onSelect,
}: VariablePickerPopoverProps) {
  const [open, setOpen] = useState(false);
  const [mounted, setMounted] = useState(false);
  const [query, setQuery] = useState("");
  const [activeCategory, setActiveCategory] = useState<string>("All");
  const [highlightedIndex, setHighlightedIndex] = useState<number>(0);
  const [position, setPosition] = useState<PanelPosition | null>(null);

  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);
  const itemRefs = useRef<Record<number, HTMLButtonElement | null>>({});

  useEffect(() => {
    setMounted(true);
  }, []);

  const updatePosition = useCallback(() => {
    const trigger = triggerRef.current;
    if (!trigger) return;

    const rect = trigger.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;

    const width = Math.max(
      260,
      Math.min(TARGET_WIDTH, vw - VIEWPORT_MARGIN * 2),
    );
    const left = Math.max(
      VIEWPORT_MARGIN,
      Math.min(rect.right - width, vw - width - VIEWPORT_MARGIN),
    );

    const spaceBelow = vh - rect.bottom - TRIGGER_GAP - VIEWPORT_MARGIN;
    const spaceAbove = rect.top - TRIGGER_GAP - VIEWPORT_MARGIN;

    const openUpward =
      spaceBelow < MIN_BELOW_SPACE && spaceAbove > spaceBelow;

    if (openUpward) {
      const maxHeight = Math.max(
        180,
        Math.min(MAX_PANEL_HEIGHT, spaceAbove),
      );
      setPosition({
        left,
        bottom: vh - rect.top + TRIGGER_GAP,
        width,
        maxHeight,
        placement: "top",
      });
    } else {
      const maxHeight = Math.max(
        180,
        Math.min(MAX_PANEL_HEIGHT, spaceBelow),
      );
      setPosition({
        left,
        top: rect.bottom + TRIGGER_GAP,
        width,
        maxHeight,
        placement: "bottom",
      });
    }
  }, []);

  useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
  }, [open, updatePosition]);

  useEffect(() => {
    if (!open) return;

    const handleOutside = (event: MouseEvent) => {
      const target = event.target as Node;
      if (
        triggerRef.current?.contains(target) ||
        panelRef.current?.contains(target)
      ) {
        return;
      }
      setOpen(false);
    };

    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };

    const handleReposition = () => updatePosition();

    document.addEventListener("mousedown", handleOutside);
    document.addEventListener("keydown", handleKey);
    window.addEventListener("resize", handleReposition);
    window.addEventListener("scroll", handleReposition, true);

    return () => {
      document.removeEventListener("mousedown", handleOutside);
      document.removeEventListener("keydown", handleKey);
      window.removeEventListener("resize", handleReposition);
      window.removeEventListener("scroll", handleReposition, true);
    };
  }, [open, updatePosition]);

  useEffect(() => {
    if (open) {
      setHighlightedIndex(0);
      const id = window.requestAnimationFrame(() => {
        searchInputRef.current?.focus();
      });
      return () => window.cancelAnimationFrame(id);
    }
    setQuery("");
    setActiveCategory("All");
    setHighlightedIndex(0);
  }, [open]);

  const variables = catalog?.variables ?? [];
  const categoryOrder = catalog?.categories ?? [
    "Site",
    "Change",
    "Analysis",
    "Workflow",
    "Previous Node Outputs",
  ];

  const availableCategories = useMemo(() => {
    const present = new Set(variables.map((v) => v.category));
    return ["All", ...categoryOrder.filter((c) => present.has(c))];
  }, [variables, categoryOrder]);

  const groups = useMemo(() => {
    const base =
      activeCategory === "All"
        ? variables
        : variables.filter((v) => v.category === activeCategory);
    return filterAndGroupVariables(base, query, categoryOrder);
  }, [variables, activeCategory, query, categoryOrder]);

  const flatItems = useMemo(
    () => groups.flatMap((g) => g.items),
    [groups],
  );

  useEffect(() => {
    setHighlightedIndex(0);
  }, [query, activeCategory]);

  useEffect(() => {
    if (!open) return;
    itemRefs.current[highlightedIndex]?.scrollIntoView({
      block: "nearest",
    });
  }, [highlightedIndex, open]);

  const activeContext = previewContext ?? catalog?.sample_context ?? null;

  const handleSelectItem = (item: WorkflowVariableItem) => {
    onSelect(item);
    setOpen(false);
  };

  const handlePanelKeyDown = (event: React.KeyboardEvent) => {
    if (flatItems.length === 0) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setHighlightedIndex((prev) => (prev + 1) % flatItems.length);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setHighlightedIndex(
        (prev) => (prev - 1 + flatItems.length) % flatItems.length,
      );
    } else if (event.key === "Enter") {
      event.preventDefault();
      const targetItem = flatItems[highlightedIndex];
      if (targetItem) handleSelectItem(targetItem);
    }
  };

  const panelContent =
    open && mounted && position ? (
      <div
        ref={panelRef}
        role="dialog"
        aria-label="Insert variable"
        data-placement={position.placement}
        onKeyDown={handlePanelKeyDown}
        style={{
          position: "fixed",
          left: position.left,
          top: position.top,
          bottom: position.bottom,
          width: position.width,
          maxHeight: position.maxHeight,
          zIndex: 60,
        }}
        className="flex flex-col overflow-hidden rounded-lg border border-border bg-popover text-popover-foreground shadow-xl"
      >
        {/* Sticky Header + Search + Category Navigation */}
        <div className="shrink-0 border-b border-border bg-popover p-3 space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5">
              <Braces className="h-3.5 w-3.5 text-emerald-500" />
              <span className="text-xs font-semibold tracking-tight">
                Insert variable
              </span>
            </div>
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                triggerRef.current?.focus();
              }}
              aria-label="Close variable picker"
              className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>

          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-muted-foreground" />
            <input
              ref={searchInputRef}
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              aria-label="Search variables"
              placeholder="Search variables (url, summary, severity, impact...)"
              className="w-full rounded-md border border-input bg-background pl-8 pr-2.5 py-1.5 text-xs focus:outline-none focus:ring-1 focus:ring-ring"
            />
          </div>

          {availableCategories.length > 2 && (
            <div
              role="tablist"
              aria-label="Variable categories"
              className="flex items-center gap-1.5 overflow-x-auto pb-0.5"
            >
              {availableCategories.map((cat) => (
                <button
                  key={cat}
                  type="button"
                  role="tab"
                  aria-selected={activeCategory === cat}
                  onClick={() => setActiveCategory(cat)}
                  className={`whitespace-nowrap shrink-0 rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors ${
                    activeCategory === cat
                      ? "bg-primary text-primary-foreground shadow-xs"
                      : "bg-muted/80 text-muted-foreground hover:bg-muted hover:text-foreground"
                  }`}
                >
                  {cat}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Scrollable Variable List */}
        <div
          role="listbox"
          aria-label="Available workflow variables"
          className="flex-1 min-h-0 overflow-y-auto p-2 space-y-3"
        >
          {loading ? (
            <p className="px-2 py-6 text-center text-xs text-muted-foreground">
              Loading backend variables...
            </p>
          ) : groups.length === 0 ? (
            <p className="px-2 py-6 text-center text-xs text-muted-foreground">
              {variables.length === 0
                ? "Variable catalog is currently unavailable. You can still type {{expressions}} manually."
                : "No matching variables found."}
            </p>
          ) : (
            (() => {
              let runningIndex = 0;
              return groups.map((group) => (
                <div key={group.category} className="space-y-1">
                  <div className="flex items-center gap-1.5 px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                    {group.category === "Previous Node Outputs" && (
                      <Sparkles className="h-3 w-3 text-purple-400" />
                    )}
                    <span>{group.category}</span>
                  </div>
                  <div className="space-y-1">
                    {group.items.map((item) => {
                      const itemIndex = runningIndex++;
                      const isHighlighted = itemIndex === highlightedIndex;
                      const resolved = resolveContextPath(
                        activeContext,
                        item.path,
                        catalog?.aliases,
                      );
                      const previewStr = resolved.found
                        ? typeof resolved.value === "object"
                          ? JSON.stringify(resolved.value)
                          : String(resolved.value)
                        : null;

                      return (
                        <button
                          key={item.path}
                          ref={(el) => {
                            itemRefs.current[itemIndex] = el;
                          }}
                          type="button"
                          role="option"
                          aria-selected={isHighlighted}
                          onMouseEnter={() => setHighlightedIndex(itemIndex)}
                          onClick={() => handleSelectItem(item)}
                          className={`w-full rounded-md border px-2.5 py-2 text-left transition-colors space-y-1 ${
                            isHighlighted
                              ? "border-primary/40 bg-accent text-accent-foreground"
                              : "border-transparent hover:bg-accent/60"
                          }`}
                        >
                          <div className="flex items-start justify-between gap-2">
                            <span className="text-xs font-medium leading-snug break-words">
                              {item.label}
                            </span>
                            <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] font-mono text-muted-foreground shrink-0">
                              {item.type}
                            </span>
                          </div>
                          <div className="flex items-center gap-1.5">
                            <code className="rounded bg-muted/70 px-1.5 py-0.5 font-mono text-[11px] text-emerald-700 dark:text-emerald-300 break-all">
                              {item.token}
                            </code>
                          </div>
                          {previewStr !== null && (
                            <p className="text-[11px] text-muted-foreground line-clamp-2 break-words">
                              Preview: <span className="text-foreground/80">{previewStr}</span>
                            </p>
                          )}
                        </button>
                      );
                    })}
                  </div>
                </div>
              ));
            })()
          )}
        </div>
      </div>
    ) : null;

  return (
    <div className="relative">
      <Button
        ref={triggerRef}
        type="button"
        size="sm"
        variant="outline"
        className="h-7 px-2 text-[11px] gap-1 shrink-0"
        onClick={() => setOpen((prev) => !prev)}
        title="Insert workflow variable"
        aria-label="Insert variable"
        aria-haspopup="dialog"
        aria-expanded={open}
      >
        <Braces className="h-3 w-3 text-emerald-600 dark:text-emerald-400" />
        <span className="hidden sm:inline">Variables</span>
        <ChevronDown className="h-3 w-3 opacity-60" />
      </Button>

      {mounted && panelContent ? createPortal(panelContent, document.body) : null}
    </div>
  );
}
