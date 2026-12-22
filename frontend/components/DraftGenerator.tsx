"use client";

import { useState } from "react";

import { api } from "@/lib/api";
import { PLATFORM_LABELS, PLATFORM_LIMITS } from "@/lib/format";
import { useAction, useResource } from "@/lib/hooks";
import type { Paginated, Platform, Post, Topic } from "@/lib/types";
import {
  Button,
  Card,
  CharacterCount,
  ErrorNote,
  Field,
  PlatformBadge,
  inputClasses,
} from "./ui";

/**
 * Generate draft posts and load one into the composer.
 *
 * Drafts are never published from here — picking one fills the editor, and the
 * author still writes the final version and schedules it by hand.
 */
export function DraftGenerator({
  onPick,
}: {
  onPick: (draft: Post) => void;
}) {
  const topics = useResource<Paginated<Topic>>("/topics/?is_active=true");

  const [open, setOpen] = useState(false);
  const [count, setCount] = useState(3);
  const [topicId, setTopicId] = useState("");
  const [guidance, setGuidance] = useState("");
  const [drafts, setDrafts] = useState<Post[] | null>(null);

  const generate = useAction(async () => {
    const body: Record<string, unknown> = { count };
    if (topicId) body.topic = Number(topicId);
    if (guidance.trim()) body.guidance = guidance.trim();

    setDrafts(await api<Post[]>("/posts/generate/", { method: "POST", body }));
  });

  if (!open) {
    return (
      <Card className="flex flex-wrap items-center justify-between gap-3 p-5">
        <div>
          <h2 className="text-sm font-medium">Out of ideas?</h2>
          <p className="mt-0.5 text-xs text-muted">
            Generate drafts from your topics, then edit one into shape.
          </p>
        </div>
        <Button variant="secondary" onClick={() => setOpen(true)}>
          Generate ideas
        </Button>
      </Card>
    );
  }

  return (
    <Card className="flex flex-col gap-4 p-5">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 className="text-sm font-medium">Generate ideas</h2>
          <p className="mt-0.5 text-xs text-muted">
            Writes both versions — a tight one for X, a longer one for LinkedIn.
          </p>
        </div>
        <button
          onClick={() => setOpen(false)}
          className="text-xs text-muted transition hover:text-foreground"
        >
          Close
        </button>
      </div>

      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="How many">
          <select
            className={inputClasses}
            value={count}
            onChange={(e) => setCount(Number(e.target.value))}
          >
            {[1, 2, 3, 4, 5].map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </Field>

        <Field label="Topic" hint="Optional.">
          <select
            className={inputClasses}
            value={topicId}
            onChange={(e) => setTopicId(e.target.value)}
          >
            <option value="">Any topic</option>
            {(topics.data?.results ?? []).map((topic) => (
              <option key={topic.id} value={topic.id}>
                {topic.name}
              </option>
            ))}
          </select>
        </Field>

        <Field label="Direction" hint="Optional nudge for this batch.">
          <input
            className={inputClasses}
            value={guidance}
            onChange={(e) => setGuidance(e.target.value)}
            placeholder="the scheduler I just built"
          />
        </Field>
      </div>

      <ErrorNote>{generate.error}</ErrorNote>

      <div>
        <Button loading={generate.pending} onClick={() => generate.run()}>
          {drafts ? "Generate more" : "Generate"}
        </Button>
      </div>

      {drafts && drafts.length > 0 && (
        <div className="flex flex-col gap-3 border-t border-border-subtle pt-4">
          <p className="text-xs text-muted">
            Pick one to load into the editor. Nothing is scheduled until you say so.
          </p>
          {drafts.map((draft) => (
            <DraftCard key={draft.id} draft={draft} onPick={onPick} />
          ))}
        </div>
      )}
    </Card>
  );
}

function DraftCard({
  draft,
  onPick,
}: {
  draft: Post;
  onPick: (draft: Post) => void;
}) {
  const [platform, setPlatform] = useState<Platform>("linkedin");
  const text = draft.platform_variants[platform] ?? draft.body;

  return (
    <div className="rounded-lg border border-border-subtle p-3">
      <div className="flex flex-wrap items-center gap-2">
        <p className="text-sm font-medium">{draft.title || "Untitled"}</p>
        <div className="ml-auto flex items-center gap-1">
          {(Object.keys(PLATFORM_LIMITS) as Platform[]).map((option) => (
            <button
              key={option}
              onClick={() => setPlatform(option)}
              className={`rounded px-2 py-1 text-xs transition ${
                platform === option
                  ? "bg-surface-muted font-medium text-foreground"
                  : "text-muted hover:text-foreground"
              }`}
              aria-pressed={platform === option}
            >
              {PLATFORM_LABELS[option]}
            </button>
          ))}
        </div>
      </div>

      <p className="wrap-post mt-2 text-sm text-muted">{text}</p>

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <CharacterCount count={text.length} limit={PLATFORM_LIMITS[platform]} />
        {draft.tags.length > 0 && (
          <span className="text-xs text-muted">
            {draft.tags.map((tag) => `#${tag}`).join(" ")}
          </span>
        )}
        <div className="ml-auto flex items-center gap-2">
          <PlatformBadge platform={platform} />
          <Button
            variant="secondary"
            onClick={() => onPick(draft)}
            className="!px-2.5 !py-1 !text-xs"
          >
            Use this
          </Button>
        </div>
      </div>
    </div>
  );
}
