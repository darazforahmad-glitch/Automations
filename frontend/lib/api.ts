"use client";

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8080/api/v1";

const ACCESS_KEY = "scheduler.access";
const REFRESH_KEY = "scheduler.refresh";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly payload?: unknown,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export class AuthError extends ApiError {
  constructor(message = "Session expired") {
    super(message, 401);
    this.name = "AuthError";
  }
}

// --- token storage ----------------------------------------------------------

const AUTH_EVENT = "scheduler:auth-changed";

function notifyAuthChanged() {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(AUTH_EVENT));
  }
}

export const tokens = {
  get access() {
    return typeof window === "undefined" ? null : localStorage.getItem(ACCESS_KEY);
  },
  get refresh() {
    return typeof window === "undefined" ? null : localStorage.getItem(REFRESH_KEY);
  },
  set(access: string, refresh?: string) {
    localStorage.setItem(ACCESS_KEY, access);
    if (refresh) localStorage.setItem(REFRESH_KEY, refresh);
    notifyAuthChanged();
  },
  clear() {
    localStorage.removeItem(ACCESS_KEY);
    localStorage.removeItem(REFRESH_KEY);
    notifyAuthChanged();
  },
};

/**
 * Subscribe to sign-in/sign-out. `storage` covers other tabs; the custom event
 * covers this one, since `storage` does not fire in the tab that wrote it.
 */
export function subscribeToAuth(callback: () => void): () => void {
  window.addEventListener(AUTH_EVENT, callback);
  window.addEventListener("storage", callback);
  return () => {
    window.removeEventListener(AUTH_EVENT, callback);
    window.removeEventListener("storage", callback);
  };
}

/** Pull a readable message out of DRF's various error shapes. */
function describeError(payload: unknown, status: number): string {
  if (typeof payload === "string" && payload) return payload;
  if (payload && typeof payload === "object") {
    const record = payload as Record<string, unknown>;
    if (typeof record.detail === "string") return record.detail;
    const fieldErrors = Object.entries(record)
      .map(([field, value]) => {
        const text = Array.isArray(value) ? value.join(" ") : String(value);
        return field === "non_field_errors" ? text : `${field}: ${text}`;
      })
      .filter(Boolean);
    if (fieldErrors.length) return fieldErrors.join("\n");
  }
  return `Request failed (${status})`;
}

async function parseBody(response: Response): Promise<unknown> {
  if (response.status === 204) return null;
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

async function refreshAccessToken(): Promise<boolean> {
  const refresh = tokens.refresh;
  if (!refresh) return false;

  const response = await fetch(`${API_BASE}/auth/token/refresh/`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh }),
  });
  if (!response.ok) {
    tokens.clear();
    return false;
  }
  const data = (await response.json()) as { access: string; refresh?: string };
  tokens.set(data.access, data.refresh);
  return true;
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  /** Internal: prevents an infinite refresh loop on a second 401. */
  retrying?: boolean;
}

export async function api<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, retrying = false } = options;
  const access = tokens.access;

  // DRF returns absolute `next`/`previous` links, so accept either form and
  // only prefix the relative ones.
  const url = /^https?:\/\//.test(path) ? path : `${API_BASE}${path}`;

  const response = await fetch(url, {
    method,
    headers: {
      "Content-Type": "application/json",
      ...(access ? { Authorization: `Bearer ${access}` } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });

  if (response.status === 401 && !retrying) {
    // The access token lives 12 hours; a long-open dashboard will hit this.
    if (await refreshAccessToken()) {
      return api<T>(path, { ...options, retrying: true });
    }
    throw new AuthError();
  }

  const payload = await parseBody(response);

  if (!response.ok) {
    if (response.status === 401) throw new AuthError();
    throw new ApiError(describeError(payload, response.status), response.status, payload);
  }
  return payload as T;
}

// --- auth -------------------------------------------------------------------

export async function login(username: string, password: string): Promise<void> {
  const response = await fetch(`${API_BASE}/auth/token/`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  const payload = await parseBody(response);
  if (!response.ok) {
    throw new ApiError(
      response.status === 401
        ? "Wrong username or password."
        : describeError(payload, response.status),
      response.status,
    );
  }
  const data = payload as { access: string; refresh: string };
  tokens.set(data.access, data.refresh);
}

export function logout(): void {
  tokens.clear();
}

export function isLoggedIn(): boolean {
  return Boolean(tokens.access);
}
