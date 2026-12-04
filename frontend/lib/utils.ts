import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function formatDistanceToNow(value: string | Date): string {
  const normalizedValue =
    typeof value === "string" && !/[zZ]|[+-]\d{2}:?\d{2}$/.test(value)
      ? `${value}Z`
      : value;
  const timestamp = normalizedValue instanceof Date
    ? normalizedValue.getTime()
    : Date.parse(normalizedValue);
  if (!Number.isFinite(timestamp)) return "unknown";

  const seconds = Math.max(0, Math.floor((Date.now() - timestamp) / 1000));
  if (seconds < 60) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d ago`;
  const months = Math.floor(days / 30);
  if (months < 12) return `${months}mo ago`;
  return `${Math.floor(months / 12)}y ago`;
}

export function formatChangeMetric(change: {
  change_metric?: string;
  metric_value?: number | null;
  change_score: number;
}): string {
  if (change.change_metric === "entity_percent" && change.metric_value != null) {
    return `${change.metric_value.toFixed(1)}% entity change`;
  }
  if (change.change_metric === "meaningful_change") {
    return "Meaningful change";
  }
  return `${change.change_score.toFixed(1)}% content change`;
}
