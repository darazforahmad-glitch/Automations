"use client";

import { useState } from "react";

import { api } from "@/lib/api";
import { formatRelative, formatTime } from "@/lib/format";
import { useAction } from "@/lib/hooks";
import type { Publication, PublishLogEntry } from "@/lib/types";
import {
  Button,
  CharacterCount,
  ErrorNote,
  PlatformBadge,
  StatusBadge,
} from "./ui";

export function PublicationRow({
  publication,
  onChange,
}: {
  publication: Publication;
  onChange: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [logs, setLogs] = useState<PublishLogEntry[] | null>(null);

  const cancel = useAction(async () => {
    await api(`/publications/${publication.id}/cancel/`, { method: "POST" });
    onChange();
  });

  const retry = useAction(async () => {
    await api(`/publications/${publication.id}/retry/`, { method: "POST" });
    onChange();
  });

  async function toggleLogs() {
    const next = !expanded;
    setExpanded(next);
    if (next && logs === null) {
      setLogs(await api<PublishLogEntry[]>(`/publications/${publication.id}/logs/`));
    }
  }

  const canCancel = ["draft", "queued", "failed"].includes(publication.status);

  return (
    <div className="border-b border-border-subtle px-4 py-3 last:border-b-0">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <PlatformBadge platform={publication.platform} />
        <span className="text-sm font-medium tabular-nums">
          {formatTime(publication.scheduled_at)}
        </span>
        <StatusBadge status={publication.status} />
        <span className="text-xs text-muted">
          {publication.status === "published" && publication.published_at
            ? `published ${formatRelative(publication.published_at)}`
            : formatRelative(publication.scheduled_at)}
        </span>

        <div className="ml-auto flex items-center gap-1.5">
          <CharacterCount
            count={publication.character_count}
            limit={publication.text_limit}
          />
          {publication.permalink && (
            <a
              href={publication.permalink}
              target="_blank"
              rel="noreferrer"
              className="rounded-lg px-2 py-1 text-xs text-accent hover:underline"
            >
              View
            </a>
          )}
          {publication.status === "failed" && !publication.remote_id && (
            <Button
              variant="secondary"
              loading={retry.pending}
              onClick={() => retry.run()}
              className="!px-2 !py-1 !text-xs"
            >
              Retry
            </Button>
          )}
          {canCancel && (
            <Button
              variant="ghost"
              loading={cancel.pending}
              onClick={() => cancel.run()}
              className="!px-2 !py-1 !text-xs"
            >
              Cancel
            </Button>
          )}
          <button
            onClick={toggleLogs}
            className="rounded-lg px-2 py-1 text-xs text-muted transition hover:text-foreground"
            aria-expanded={expanded}
          >
            {expanded ? "Hide" : "Details"}
          </button>
        </div>
      </div>

      <p className="wrap-post mt-2 line-clamp-2 text-sm text-muted">
        {publication.rendered_text}
      </p>

      {publication.last_error && (
        <p className="mt-2 text-xs whitespace-pre-line text-red-600 dark:text-red-400">
          {publication.last_error}
        </p>
      )}

      <ErrorNote>{cancel.error ?? retry.error}</ErrorNote>

      {expanded && (
        <div className="mt-3 rounded-lg bg-surface-muted p-3">
          <p className="wrap-post text-sm">{publication.rendered_text}</p>
          <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-1 text-xs text-muted sm:grid-cols-4">
            <div>
              <dt className="font-medium text-foreground">Attempts</dt>
              <dd>
                {publication.attempts} / {publication.max_attempts}
              </dd>
            </div>
            <div>
              <dt className="font-medium text-foreground">Account</dt>
              <dd>{publication.account_handle || "—"}</dd>
            </div>
            <div className="col-span-2">
              <dt className="font-medium text-foreground">Remote ID</dt>
              <dd className="truncate">{publication.remote_id || "—"}</dd>
            </div>
          </dl>

          {logs && logs.length > 0 && (
            <ol className="mt-3 space-y-1 border-t border-border-subtle pt-3">
              {[...logs].reverse().map((entry) => (
                <li key={entry.id} className="flex gap-2 text-xs text-muted">
                  <span className="tabular-nums">{formatTime(entry.created_at)}</span>
                  <span className="font-medium text-foreground">{entry.event}</span>
                  <span className="wrap-post">{entry.message}</span>
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
    </div>
  );
}
