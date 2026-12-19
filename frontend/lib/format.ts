import type { Platform, PublicationStatus } from "./types";

export const PLATFORM_LABELS: Record<Platform, string> = {
  x: "X",
  linkedin: "LinkedIn",
};

export const PLATFORM_LIMITS: Record<Platform, number> = {
  x: 280,
  linkedin: 3000,
};

/** Tailwind classes per status. Published/failed must be distinguishable at a glance. */
export const STATUS_STYLES: Record<PublicationStatus, string> = {
  draft: "bg-slate-500/10 text-slate-600 dark:text-slate-300 ring-slate-500/20",
  queued: "bg-sky-500/10 text-sky-700 dark:text-sky-300 ring-sky-500/20",
  claimed: "bg-indigo-500/10 text-indigo-700 dark:text-indigo-300 ring-indigo-500/20",
  publishing: "bg-amber-500/10 text-amber-700 dark:text-amber-300 ring-amber-500/20",
  published: "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 ring-emerald-500/20",
  failed: "bg-red-500/10 text-red-700 dark:text-red-300 ring-red-500/20",
  cancelled: "bg-slate-500/10 text-slate-500 dark:text-slate-400 ring-slate-500/20",
  skipped: "bg-orange-500/10 text-orange-700 dark:text-orange-300 ring-orange-500/20",
};

export function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatTime(iso: string): string {
  return new Date(iso).toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatDayHeading(iso: string): string {
  const date = new Date(iso);
  const today = new Date();
  const tomorrow = new Date(today);
  tomorrow.setDate(today.getDate() + 1);

  const sameDay = (a: Date, b: Date) => a.toDateString() === b.toDateString();
  if (sameDay(date, today)) return "Today";
  if (sameDay(date, tomorrow)) return "Tomorrow";

  return date.toLocaleDateString(undefined, {
    weekday: "long",
    month: "short",
    day: "numeric",
  });
}

/** "in 3 hours" / "2 days ago" — relative to now. */
export function formatRelative(iso: string): string {
  const diffMs = new Date(iso).getTime() - Date.now();
  const formatter = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
  const units: [Intl.RelativeTimeFormatUnit, number][] = [
    ["day", 86_400_000],
    ["hour", 3_600_000],
    ["minute", 60_000],
  ];

  for (const [unit, ms] of units) {
    if (Math.abs(diffMs) >= ms) {
      return formatter.format(Math.round(diffMs / ms), unit);
    }
  }
  return "just now";
}

/** Group publications by calendar day, preserving chronological order. */
export function groupByDay<T extends { scheduled_at: string }>(
  items: T[],
): [string, T[]][] {
  const groups = new Map<string, T[]>();
  for (const item of items) {
    const key = new Date(item.scheduled_at).toDateString();
    const bucket = groups.get(key);
    if (bucket) bucket.push(item);
    else groups.set(key, [item]);
  }
  return [...groups.entries()];
}
