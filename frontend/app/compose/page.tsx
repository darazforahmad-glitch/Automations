"use client";

import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";

import { AuthGate } from "@/components/AuthGate";
import { DraftGenerator } from "@/components/DraftGenerator";
import {
  Button,
  Card,
  CharacterCount,
  EmptyState,
  ErrorNote,
  Field,
  PlatformBadge,
  Spinner,
  inputClasses,
} from "@/components/ui";
import { api } from "@/lib/api";
import { PLATFORM_LABELS, PLATFORM_LIMITS } from "@/lib/format";
import { useAction, useResource } from "@/lib/hooks";
import type { Paginated, Platform, Post, Publication, SocialAccount } from "@/lib/types";

export default function ComposePage() {
  return (
    <AuthGate>
      <Composer />
    </AuthGate>
  );
}

/** Trim the same way the backend does, so the preview matches what ships. */
function previewFor(body: string, platform: Platform): string {
  const limit = PLATFORM_LIMITS[platform];
  const text = body.trim();
  if (text.length <= limit) return text;
  let truncated = text.slice(0, limit - 1).trimEnd();
  if (truncated.includes(" ")) {
    truncated = truncated.slice(0, truncated.lastIndexOf(" ")).trimEnd();
  }
  return `${truncated}…`;
}

function toIsoUtc(localValue: string): string {
  // datetime-local gives wall-clock time with no zone; the Date constructor
  // reads it as local, which is exactly what the user meant.
  return new Date(localValue).toISOString();
}

function Composer() {
  const router = useRouter();
  const accounts = useResource<Paginated<SocialAccount>>("/accounts/");

  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [selected, setSelected] = useState<number[]>([]);
  const [overrides, setOverrides] = useState<Partial<Record<Platform, string>>>({});
  const [editing, setEditing] = useState<Platform | null>(null);
  const [when, setWhen] = useState("");
  const [result, setResult] = useState<Publication[] | null>(null);
  // Set when the composer was filled from a generated draft, so submitting
  // updates that draft rather than creating a second post for the same idea.
  const [draftId, setDraftId] = useState<number | null>(null);

  const usable = useMemo(
    () => (accounts.data?.results ?? []).filter((a) => a.status === "active"),
    [accounts.data],
  );

  const selectedPlatforms = useMemo(
    () =>
      [...new Set(usable.filter((a) => selected.includes(a.id)).map((a) => a.platform))],
    [usable, selected],
  );

  function textFor(platform: Platform): string {
    return overrides[platform] ?? previewFor(body, platform);
  }

  const overLimit = selectedPlatforms.filter(
    (platform) => textFor(platform).length > PLATFORM_LIMITS[platform],
  );

  function toggleAccount(id: number) {
    setSelected((current) =>
      current.includes(id) ? current.filter((x) => x !== id) : [...current, id],
    );
  }

  function loadDraft(draft: Post) {
    setDraftId(draft.id);
    setTitle(draft.title);
    setBody(draft.body);
    // Keep the generated per-platform copy as editable overrides.
    setOverrides({ ...draft.platform_variants });
    setEditing(null);
  }

  const submit = useAction(async (publishNow: boolean) => {
    const post = draftId
      ? await api<Post>(`/posts/${draftId}/`, {
          method: "PATCH",
          body: { title, body, status: "approved" },
        })
      : await api<Post>("/posts/", {
          method: "POST",
          body: { title, body, status: "approved" },
        });

    const payload: Record<string, unknown> = { account_ids: selected };
    if (!publishNow && when) payload.scheduled_at = toIsoUtc(when);
    // Only send overrides the user actually edited; the rest render server-side.
    if (Object.keys(overrides).length) payload.texts = overrides;

    const publications = await api<Publication[]>(
      `/posts/${post.id}/${publishNow ? "publish-now" : "schedule"}/`,
      { method: "POST", body: payload },
    );
    setResult(publications);
    return publications;
  });

  if (accounts.loading) {
    return (
      <div className="flex justify-center py-16 text-muted">
        <Spinner className="h-6 w-6" />
      </div>
    );
  }

  if (usable.length === 0) {
    return (
      <Card>
        <EmptyState
          title="No connected accounts"
          hint="Connect LinkedIn or X before writing — a post needs somewhere to go."
          action={
            <Button variant="secondary" onClick={() => router.push("/accounts")}>
              Go to Accounts
            </Button>
          }
        />
      </Card>
    );
  }

  if (result) {
    return (
      <Card className="p-6">
        <h1 className="text-lg font-semibold">Scheduled</h1>
        <ul className="mt-4 flex flex-col gap-2">
          {result.map((publication) => (
            <li key={publication.id} className="flex items-center gap-2 text-sm">
              <PlatformBadge platform={publication.platform} />
              <span className="text-muted">
                {new Date(publication.scheduled_at).toLocaleString()}
              </span>
            </li>
          ))}
        </ul>
        <div className="mt-6 flex gap-2">
          <Button onClick={() => router.push("/queue")}>View queue</Button>
          <Button
            variant="secondary"
            onClick={() => {
              setResult(null);
              setTitle("");
              setBody("");
              setOverrides({});
              setWhen("");
              setDraftId(null);
            }}
          >
            Write another
          </Button>
        </div>
      </Card>
    );
  }

  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Compose</h1>
        <p className="mt-0.5 text-sm text-muted">
          Write once, adjust per platform, then pick a time.
        </p>
      </div>

      <DraftGenerator onPick={loadDraft} />

      <Card className="flex flex-col gap-5 p-5">
        <Field label="Title" hint="For your own reference — never published.">
          <input
            className={inputClasses}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="Consistency beats intensity"
          />
        </Field>

        <Field label="Post">
          <textarea
            className={`${inputClasses} min-h-44 resize-y font-normal`}
            value={body}
            onChange={(e) => setBody(e.target.value)}
            placeholder="What did you learn today?"
          />
        </Field>

        <div className="flex flex-wrap gap-4">
          {(Object.keys(PLATFORM_LIMITS) as Platform[]).map((platform) => (
            <div key={platform} className="flex items-center gap-1.5">
              <PlatformBadge platform={platform} />
              <CharacterCount
                count={textFor(platform).length}
                limit={PLATFORM_LIMITS[platform]}
              />
            </div>
          ))}
        </div>
      </Card>

      <Card className="flex flex-col gap-4 p-5">
        <div>
          <h2 className="text-sm font-medium">Post to</h2>
          <p className="mt-0.5 text-xs text-muted">
            Each account succeeds or fails on its own.
          </p>
        </div>
        <div className="flex flex-col gap-2">
          {usable.map((account) => (
            <label
              key={account.id}
              className="flex cursor-pointer items-center gap-3 rounded-lg border border-border-subtle px-3 py-2 transition hover:bg-surface-muted"
            >
              <input
                type="checkbox"
                checked={selected.includes(account.id)}
                onChange={() => toggleAccount(account.id)}
                className="h-4 w-4 accent-[var(--accent)]"
              />
              <PlatformBadge platform={account.platform} />
              <span className="text-sm">{account.handle || account.display_name}</span>
            </label>
          ))}
        </div>
      </Card>

      {selectedPlatforms.length > 0 && (
        <Card className="flex flex-col gap-4 p-5">
          <div>
            <h2 className="text-sm font-medium">Per-platform copy</h2>
            <p className="mt-0.5 text-xs text-muted">
              Optional. Left alone, the body above is trimmed to fit each limit.
            </p>
          </div>
          <div className="flex flex-wrap gap-1">
            {selectedPlatforms.map((platform) => (
              <button
                key={platform}
                onClick={() => setEditing(editing === platform ? null : platform)}
                className={`rounded-lg px-3 py-1.5 text-sm transition ${
                  editing === platform
                    ? "bg-surface-muted font-medium text-foreground"
                    : "text-muted hover:text-foreground"
                }`}
              >
                {PLATFORM_LABELS[platform]}
                {overrides[platform] !== undefined && " ·"}
              </button>
            ))}
          </div>

          {editing && (
            <div className="flex flex-col gap-2">
              <textarea
                className={`${inputClasses} min-h-36 resize-y`}
                value={textFor(editing)}
                onChange={(e) =>
                  setOverrides((current) => ({ ...current, [editing]: e.target.value }))
                }
              />
              <div className="flex items-center justify-between">
                <CharacterCount
                  count={textFor(editing).length}
                  limit={PLATFORM_LIMITS[editing]}
                />
                {overrides[editing] !== undefined && (
                  <button
                    onClick={() =>
                      setOverrides((current) => {
                        const next = { ...current };
                        delete next[editing];
                        return next;
                      })
                    }
                    className="text-xs text-muted hover:text-foreground"
                  >
                    Reset to body
                  </button>
                )}
              </div>
            </div>
          )}
        </Card>
      )}

      <Card className="flex flex-col gap-4 p-5">
        <Field
          label="When"
          hint="Leave empty to use the next free slot from your schedule preference."
        >
          <input
            type="datetime-local"
            className={inputClasses}
            value={when}
            onChange={(e) => setWhen(e.target.value)}
          />
        </Field>

        {overLimit.length > 0 && (
          <ErrorNote>
            {`Too long for ${overLimit.map((p) => PLATFORM_LABELS[p]).join(", ")}. Trim the copy before scheduling.`}
          </ErrorNote>
        )}
        <ErrorNote>{submit.error}</ErrorNote>

        <div className="flex flex-wrap gap-2">
          <Button
            loading={submit.pending}
            disabled={!body.trim() || selected.length === 0 || overLimit.length > 0}
            onClick={() => submit.run(false)}
          >
            Schedule
          </Button>
          <Button
            variant="secondary"
            loading={submit.pending}
            disabled={!body.trim() || selected.length === 0 || overLimit.length > 0}
            onClick={() => submit.run(true)}
          >
            Publish now
          </Button>
        </div>
      </Card>
    </div>
  );
}
