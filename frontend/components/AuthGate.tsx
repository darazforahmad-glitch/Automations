"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { useAuthStatus } from "@/lib/hooks";
import { Spinner } from "./ui";

/**
 * Client-side auth gate.
 *
 * The JWT lives in localStorage, unreadable during prerendering, so the status
 * starts as `null` and resolves after hydration — which is what stops a
 * signed-out visitor briefly seeing the dashboard.
 */
export function AuthGate({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const signedIn = useAuthStatus();

  useEffect(() => {
    if (signedIn === false) router.replace("/login");
  }, [signedIn, router]);

  if (signedIn === null) {
    return (
      <div className="flex min-h-[60vh] items-center justify-center text-muted">
        <Spinner className="h-6 w-6" />
      </div>
    );
  }
  if (!signedIn) return null;
  return <>{children}</>;
}
