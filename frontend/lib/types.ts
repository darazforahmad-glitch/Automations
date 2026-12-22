export type Platform = "x" | "linkedin";

export type PublicationStatus =
  | "draft"
  | "queued"
  | "claimed"
  | "publishing"
  | "published"
  | "failed"
  | "cancelled"
  | "skipped";

export interface SocialAccount {
  id: number;
  platform: Platform;
  platform_label: string;
  handle: string;
  display_name: string;
  status: "active" | "needs_reauth" | "revoked";
  scopes: string[];
  expires_at: string | null;
  expires_in_days: number | null;
  needs_attention: boolean;
  can_refresh: boolean;
  last_error: string;
  last_published_at: string | null;
  created_at: string;
}

export interface Publication {
  id: number;
  post: number;
  post_title: string;
  account: number;
  account_handle: string;
  platform: Platform;
  rendered_text: string;
  character_count: number;
  text_limit: number;
  scheduled_at: string;
  status: PublicationStatus;
  attempts: number;
  max_attempts: number;
  can_retry: boolean;
  remote_id: string;
  permalink: string;
  published_at: string | null;
  last_error: string;
  created_at: string;
}

export interface PlatformCount {
  characters: number;
  limit: number;
  over_limit: boolean;
}

export interface Post {
  id: number;
  title: string;
  body: string;
  topic: number | null;
  topic_name: string | null;
  tags: string[];
  /** Per-platform copy, keyed by platform. Wins over the shared body. */
  platform_variants: Partial<Record<Platform, string>>;
  status: "draft" | "approved" | "archived";
  source: "manual" | "ai";
  platform_counts: Record<Platform, PlatformCount>;
  publications: Publication[];
  created_at: string;
  updated_at: string;
}

export interface Topic {
  id: number;
  name: string;
  description: string;
  is_active: boolean;
  post_count: number;
  created_at: string;
}

export interface QueueSummary {
  queued: number;
  published: number;
  failed: number;
  upcoming: number;
  next_publication: Publication | null;
}

export interface SchedulePreference {
  timezone_name: string;
  daily_slots: string[];
  weekdays_only: boolean;
  /** How the author describes their own voice, passed to the drafting model. */
  writing_voice: string;
  updated_at: string;
}

export interface PublishLogEntry {
  id: number;
  event: string;
  message: string;
  detail: Record<string, unknown>;
  created_at: string;
}

export interface Paginated<T> {
  count: number;
  next: string | null;
  previous: string | null;
  results: T[];
}
