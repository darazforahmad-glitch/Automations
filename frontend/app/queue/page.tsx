"use client";

import Link from "next/link";
import { useState } from "react";

import { AuthGate } from "@/components/AuthGate";
import { PublicationRow } from "@/components/PublicationRow";
import { Button, Card, EmptyState, ErrorNote, Spinner } from "@/components/ui";
import { formatDayHeading, formatRelative, groupByDay } from "@/lib/format";
import { usePaginatedResource, useResource } from "@/lib/hooks";
import type { Publication, QueueSummary } from "@/lib/types";

const FILTERS = [
  { key: "upcoming", label: "Upcoming" },
  { key: "published", label: "Published" },
  { key: "failed", label: "Needs attention" },
  { key: "all", label: "All" },
] as const;

type FilterKey = (typeof FILTERS)[number]["key"];

function buildPath(filter: FilterKey): string {
  const params = new URLSearchParams({ ordering: "scheduled_at" });
  if (filter === "upcoming") {
    params.set("status", "queued");
  } else if (filter === "published") {
    params.set("status", "published");
    params.set("ordering", "-scheduled_at");
  } else if (filter === "failed") {
    params.set("status", "failed");
  }
  return `/publications/?${params}`;
}

export default function QueuePage() {
  return (
    <AuthGate>
      <Queue />
    </AuthGate>
  );
}

function Queue() {
  const [filter, setFilter] = useState<FilterKey>("upcoming");

  // The worker publishes in the background, so poll to keep statuses honest.
  const summary = useResource<QueueSummary>("/publications/summary/", {
    refreshMs: 20_000,
  });
  const publications = usePaginatedResource<Publication>(buildPath(filter), {
    refreshMs: 20_000,
  });

  function reloadAll() {
    summary.reload();
    publications.reload();
  }

  const groups = groupByDay(publications.items);

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Queue</h1>
          <p className="mt-0.5 text-sm text-muted">
            {summary.data?.next_publication
              ? `Next post goes out ${formatRelative(summary.data.next_publication.scheduled_at)}.`
              : "Nothing scheduled yet."}
          </p>
        </div>
        <Link href="/compose">
          <Button>New post</Button>
        </Link>
      </div>

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat label="Queued" value={summary.data?.queued} />
        <Stat label="Upcoming" value={summary.data?.upcoming} />
        <Stat label="Published" value={summary.data?.published} />
        <Stat label="Failed" value={summary.data?.failed} tone="danger" />
      </div>

      <div className="flex flex-wrap items-center gap-1">
        {FILTERS.map((option) => (
          <button
            key={option.key}
            onClick={() => setFilter(option.key)}
            className={`rounded-lg px-3 py-1.5 text-sm transition ${
              filter === option.key
                ? "bg-surface-muted font-medium text-foreground"
                : "text-muted hover:text-foreground"
            }`}
          >
            {option.label}
          </button>
        ))}
        {publications.count > 0 && (
          <span className="ml-auto text-xs text-muted tabular-nums">
            {publications.items.length < publications.count
              ? `showing ${publications.items.length} of ${publications.count}`
              : `${publications.count} total`}
          </span>
        )}
      </div>

      <ErrorNote>{publications.error}</ErrorNote>

      {publications.loading ? (
        <div className="flex justify-center py-16 text-muted">
          <Spinner className="h-6 w-6" />
        </div>
      ) : groups.length === 0 ? (
        <Card>
          <EmptyState
            title="Nothing here"
            hint={
              filter === "upcoming"
                ? "Write a post and schedule it — it will show up here with the exact time it goes out."
                : "No publications match this filter."
            }
            action={
              filter === "upcoming" ? (
                <Link href="/compose">
                  <Button variant="secondary">Write your first post</Button>
                </Link>
              ) : undefined
            }
          />
        </Card>
      ) : (
        <div className="flex flex-col gap-5">
          {groups.map(([day, items]) => (
            <section key={day}>
              <h2 className="mb-2 px-1 text-xs font-semibold tracking-wide text-muted uppercase">
                {formatDayHeading(items[0].scheduled_at)}
              </h2>
              <Card>
                {items.map((publication) => (
                  <PublicationRow
                    key={publication.id}
                    publication={publication}
                    onChange={reloadAll}
                  />
                ))}
              </Card>
            </section>
          ))}

          {publications.hasMore && (
            <div className="flex justify-center">
              <Button
                variant="secondary"
                loading={publications.loadingMore}
                onClick={publications.loadMore}
              >
                Load {publications.count - publications.items.length} more
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function Stat({
  label,
  value,
  tone,
}: {
  label: string;
  value: number | undefined;
  tone?: "danger";
}) {
  const danger = tone === "danger" && (value ?? 0) > 0;
  return (
    <Card className="px-4 py-3">
      <p className="text-xs text-muted">{label}</p>
      <p
        className={`mt-0.5 text-2xl font-semibold tabular-nums ${
          danger ? "text-red-600 dark:text-red-400" : ""
        }`}
      >
        {value ?? "—"}
      </p>
    </Card>
  );
}
