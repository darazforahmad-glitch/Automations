"use client";

import type { ButtonHTMLAttributes, ReactNode } from "react";

import { PLATFORM_LABELS, STATUS_STYLES } from "@/lib/format";
import type { Platform, PublicationStatus } from "@/lib/types";

export function Card({
  children,
  className = "",
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={`rounded-xl border border-border-subtle bg-surface shadow-sm ${className}`}
    >
      {children}
    </div>
  );
}

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "ghost" | "danger";
  loading?: boolean;
};

const BUTTON_VARIANTS = {
  primary:
    "bg-accent text-accent-contrast hover:opacity-90 disabled:opacity-50",
  secondary:
    "bg-surface-muted text-foreground hover:bg-border-subtle disabled:opacity-50",
  ghost:
    "bg-transparent text-muted hover:text-foreground hover:bg-surface-muted disabled:opacity-50",
  danger:
    "bg-red-600 text-white hover:bg-red-700 disabled:opacity-50",
} as const;

export function Button({
  variant = "primary",
  loading = false,
  disabled,
  children,
  className = "",
  ...props
}: ButtonProps) {
  return (
    <button
      {...props}
      disabled={disabled || loading}
      className={`inline-flex items-center justify-center gap-2 rounded-lg px-3.5 py-2 text-sm font-medium transition disabled:cursor-not-allowed ${BUTTON_VARIANTS[variant]} ${className}`}
    >
      {loading && <Spinner className="h-3.5 w-3.5" />}
      {children}
    </button>
  );
}

export function Spinner({ className = "h-4 w-4" }: { className?: string }) {
  return (
    <svg className={`animate-spin ${className}`} viewBox="0 0 24 24" fill="none" aria-hidden>
      <circle cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" className="opacity-25" />
      <path
        d="M4 12a8 8 0 018-8"
        stroke="currentColor"
        strokeWidth="4"
        strokeLinecap="round"
        className="opacity-90"
      />
    </svg>
  );
}

export function StatusBadge({ status }: { status: PublicationStatus }) {
  return (
    <span
      className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium capitalize ring-1 ring-inset ${STATUS_STYLES[status]}`}
    >
      {status}
    </span>
  );
}

export function PlatformBadge({ platform }: { platform: Platform }) {
  const styles =
    platform === "x"
      ? "bg-slate-900 text-white dark:bg-white dark:text-slate-900"
      : "bg-[#0a66c2] text-white";
  return (
    <span
      className={`inline-flex h-6 min-w-6 items-center justify-center rounded px-1.5 text-xs font-bold ${styles}`}
      title={PLATFORM_LABELS[platform]}
    >
      {platform === "x" ? "X" : "in"}
    </span>
  );
}

export function CharacterCount({
  count,
  limit,
}: {
  count: number;
  limit: number;
}) {
  const ratio = count / limit;
  const tone =
    count > limit
      ? "text-red-600 dark:text-red-400 font-semibold"
      : ratio > 0.9
        ? "text-amber-600 dark:text-amber-400"
        : "text-muted";
  return (
    <span className={`text-xs tabular-nums ${tone}`}>
      {count}/{limit}
    </span>
  );
}

export function EmptyState({
  title,
  hint,
  action,
}: {
  title: string;
  hint?: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center gap-3 px-6 py-14 text-center">
      <p className="text-sm font-medium text-foreground">{title}</p>
      {hint && <p className="max-w-md text-sm text-muted">{hint}</p>}
      {action}
    </div>
  );
}

export function ErrorNote({ children }: { children: ReactNode }) {
  if (!children) return null;
  return (
    <p className="rounded-lg bg-red-500/10 px-3 py-2 text-sm whitespace-pre-line text-red-700 ring-1 ring-inset ring-red-500/20 dark:text-red-300">
      {children}
    </p>
  );
}

export function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="text-sm font-medium text-foreground">{label}</span>
      {children}
      {hint && <span className="text-xs text-muted">{hint}</span>}
    </label>
  );
}

export const inputClasses =
  "w-full rounded-lg border border-border-subtle bg-surface px-3 py-2 text-sm text-foreground outline-none transition placeholder:text-muted focus:border-accent focus:ring-2 focus:ring-accent/20";
