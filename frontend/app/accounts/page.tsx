"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";

import { AuthGate } from "@/components/AuthGate";
import {
  Button,
  Card,
  ErrorNote,
  Field,
  PlatformBadge,
  Spinner,
  StatusBadge,
  inputClasses,
} from "@/components/ui";
import { api } from "@/lib/api";
import { PLATFORM_LABELS } from "@/lib/format";
import { useAction, useResource } from "@/lib/hooks";
import type {
  Paginated,
  Platform,
  SchedulePreference,
  SocialAccount,
} from "@/lib/types";

const PLATFORMS: Platform[] = ["x", "linkedin"];

export default function AccountsPage() {
  return (
    <AuthGate>
      <div className="flex flex-col gap-6">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Accounts</h1>
          <p className="mt-0.5 text-sm text-muted">
            Connections and your posting schedule.
          </p>
        </div>
        <Suspense fallback={null}>
          <CallbackNotice />
        </Suspense>
        <Connections />
        <SchedulePreferences />
      </div>
    </AuthGate>
  );
}

/** Shows the outcome of an OAuth round trip (the backend redirects here). */
function CallbackNotice() {
  const params = useSearchParams();
  // Remember *which* notice was dismissed rather than a bare boolean, so a new
  // callback shows up without needing an effect to reset the flag.
  const [dismissedKey, setDismissedKey] = useState<string | null>(null);

  const connected = params.get("connected");
  const status = params.get("status");
  const detail = params.get("detail");
  const handle = params.get("handle");

  const noticeKey = `${connected}:${status}`;
  if (!connected || dismissedKey === noticeKey) return null;

  const ok = status === "ok";
  const label = PLATFORM_LABELS[connected as Platform] ?? connected;

  return (
    <div
      className={`flex items-start gap-3 rounded-xl px-4 py-3 text-sm ring-1 ring-inset ${
        ok
          ? "bg-emerald-500/10 text-emerald-800 ring-emerald-500/20 dark:text-emerald-300"
          : "bg-red-500/10 text-red-800 ring-red-500/20 dark:text-red-300"
      }`}
    >
      <p className="flex-1">
        {ok
          ? `Connected ${label}${handle ? ` as ${handle}` : ""}.`
          : `Could not connect ${label}. ${detail ?? ""}`}
      </p>
      <button
        onClick={() => setDismissedKey(noticeKey)}
        className="opacity-60 hover:opacity-100"
      >
        Dismiss
      </button>
    </div>
  );
}

function Connections() {
  const accounts = useResource<Paginated<SocialAccount>>("/accounts/");

  const connect = useAction(async (platform: Platform) => {
    const { authorize_url } = await api<{ authorize_url: string }>(
      `/accounts/${platform}/connect/`,
    );
    window.location.href = authorize_url;
  });

  const disconnect = useAction(async (id: number) => {
    await api(`/accounts/${id}/`, { method: "DELETE" });
    accounts.reload();
  });

  const existing = accounts.data?.results ?? [];
  const missing = PLATFORMS.filter((p) => !existing.some((a) => a.platform === p));

  return (
    <Card className="flex flex-col">
      <div className="border-b border-border-subtle px-5 py-4">
        <h2 className="text-sm font-medium">Connections</h2>
      </div>

      {accounts.loading && !accounts.data ? (
        <div className="flex justify-center py-10 text-muted">
          <Spinner className="h-5 w-5" />
        </div>
      ) : (
        <>
          {existing.map((account) => (
            <div
              key={account.id}
              className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-border-subtle px-5 py-4 last:border-b-0"
            >
              <PlatformBadge platform={account.platform} />
              <div className="min-w-0">
                <p className="truncate text-sm font-medium">
                  {account.handle || account.display_name || "Connected"}
                </p>
                <p className="text-xs text-muted">
                  {account.can_refresh
                    ? "Renews automatically"
                    : account.expires_in_days !== null
                      ? `Expires in ${account.expires_in_days} day${account.expires_in_days === 1 ? "" : "s"} — manual reconnect`
                      : "No expiry recorded"}
                </p>
              </div>

              <div className="ml-auto flex items-center gap-2">
                {account.status !== "active" ? (
                  <StatusBadge status="failed" />
                ) : account.needs_attention ? (
                  <span className="rounded-full bg-amber-500/10 px-2 py-0.5 text-xs font-medium text-amber-700 ring-1 ring-inset ring-amber-500/20 dark:text-amber-300">
                    expiring
                  </span>
                ) : (
                  <span className="rounded-full bg-emerald-500/10 px-2 py-0.5 text-xs font-medium text-emerald-700 ring-1 ring-inset ring-emerald-500/20 dark:text-emerald-300">
                    active
                  </span>
                )}
                <Button
                  variant="secondary"
                  loading={connect.pending}
                  onClick={() => connect.run(account.platform)}
                  className="!px-2.5 !py-1 !text-xs"
                >
                  Reconnect
                </Button>
                <Button
                  variant="ghost"
                  loading={disconnect.pending}
                  onClick={() => disconnect.run(account.id)}
                  className="!px-2.5 !py-1 !text-xs"
                >
                  Remove
                </Button>
              </div>

              {account.last_error && (
                <p className="w-full text-xs text-red-600 dark:text-red-400">
                  {account.last_error}
                </p>
              )}
            </div>
          ))}

          {missing.length > 0 && (
            <div className="flex flex-wrap items-center gap-2 px-5 py-4">
              {missing.map((platform) => (
                <Button
                  key={platform}
                  variant="secondary"
                  loading={connect.pending}
                  onClick={() => connect.run(platform)}
                >
                  Connect {PLATFORM_LABELS[platform]}
                </Button>
              ))}
            </div>
          )}

          {(connect.error || disconnect.error) && (
            <div className="px-5 pb-4">
              <ErrorNote>{connect.error ?? disconnect.error}</ErrorNote>
            </div>
          )}
        </>
      )}
    </Card>
  );
}

function SchedulePreferences() {
  const preference = useResource<SchedulePreference>("/schedule-preference/");

  if (!preference.data) {
    return (
      <Card className="p-5">
        {preference.error ? (
          <ErrorNote>{preference.error}</ErrorNote>
        ) : (
          <div className="flex justify-center text-muted">
            <Spinner className="h-5 w-5" />
          </div>
        )}
      </Card>
    );
  }

  // Keyed on the fetched record so the form seeds its fields from props instead
  // of syncing them in an effect.
  return <ScheduleForm key={preference.data.updated_at} initial={preference.data} />;
}

function ScheduleForm({ initial }: { initial: SchedulePreference }) {
  const [timezoneName, setTimezoneName] = useState(initial.timezone_name);
  const [slots, setSlots] = useState(initial.daily_slots.join(", "));
  const [weekdaysOnly, setWeekdaysOnly] = useState(initial.weekdays_only);
  const [writingVoice, setWritingVoice] = useState(initial.writing_voice ?? "");
  const [saved, setSaved] = useState(false);

  const save = useAction(async () => {
    await api<SchedulePreference>("/schedule-preference/", {
      method: "PATCH",
      body: {
        timezone_name: timezoneName,
        daily_slots: slots
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean),
        weekdays_only: weekdaysOnly,
        writing_voice: writingVoice,
      },
    });
    setSaved(true);
  });

  const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone;

  return (
    <Card className="flex flex-col gap-5 p-5">
      <div>
        <h2 className="text-sm font-medium">Posting schedule</h2>
        <p className="mt-0.5 text-xs text-muted">
          Times are local to the zone below and converted per day, so daylight
          saving never shifts your slot.
        </p>
      </div>

      <Field label="Timezone" hint={`Your browser reports ${browserZone}.`}>
        <div className="flex gap-2">
          <input
            className={inputClasses}
            value={timezoneName}
            onChange={(e) => {
              setTimezoneName(e.target.value);
              setSaved(false);
            }}
            placeholder="Asia/Karachi"
          />
          {timezoneName !== browserZone && (
            <Button
              variant="secondary"
              onClick={() => {
                setTimezoneName(browserZone);
                setSaved(false);
              }}
              className="shrink-0"
            >
              Use mine
            </Button>
          )}
        </div>
      </Field>

      <Field label="Daily slots" hint="24-hour times, comma separated. e.g. 09:15, 17:30">
        <input
          className={inputClasses}
          value={slots}
          onChange={(e) => {
            setSlots(e.target.value);
            setSaved(false);
          }}
          placeholder="09:15, 17:30"
        />
      </Field>

      <label className="flex cursor-pointer items-center gap-2.5 text-sm">
        <input
          type="checkbox"
          checked={weekdaysOnly}
          onChange={(e) => {
            setWeekdaysOnly(e.target.checked);
            setSaved(false);
          }}
          className="h-4 w-4 accent-[var(--accent)]"
        />
        Weekdays only
      </label>

      <Field
        label="Your writing voice"
        hint="Used when generating drafts. Describing how you sound works better than any tone setting."
      >
        <textarea
          className={`${inputClasses} min-h-24 resize-y`}
          value={writingVoice}
          onChange={(e) => {
            setWritingVoice(e.target.value);
            setSaved(false);
          }}
          placeholder="Dry and understated. Short sentences. Concrete numbers over adjectives. No exclamation marks."
        />
      </Field>

      <ErrorNote>{save.error}</ErrorNote>

      <div className="flex items-center gap-3">
        <Button loading={save.pending} onClick={() => save.run()}>
          Save
        </Button>
        {saved && <span className="text-xs text-muted">Saved.</span>}
      </div>
    </Card>
  );
}
