"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";

import { logout } from "@/lib/api";
import { useAuthStatus } from "@/lib/hooks";

const LINKS = [
  { href: "/queue", label: "Queue" },
  { href: "/compose", label: "Compose" },
  { href: "/accounts", label: "Accounts" },
];

export function Nav() {
  const pathname = usePathname();
  const router = useRouter();
  const signedIn = useAuthStatus();

  if (pathname === "/login") return null;

  function signOut() {
    logout();
    router.replace("/login");
  }

  return (
    <header className="sticky top-0 z-10 border-b border-border-subtle bg-surface/80 backdrop-blur">
      <nav className="mx-auto flex max-w-5xl flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3">
        <Link href="/queue" className="text-sm font-semibold tracking-tight">
          Post Scheduler
        </Link>
        <div className="flex items-center gap-1">
          {LINKS.map((link) => {
            const active = pathname.startsWith(link.href);
            return (
              <Link
                key={link.href}
                href={link.href}
                className={`rounded-lg px-3 py-1.5 text-sm transition ${
                  active
                    ? "bg-surface-muted font-medium text-foreground"
                    : "text-muted hover:text-foreground"
                }`}
              >
                {link.label}
              </Link>
            );
          })}
        </div>
        {signedIn && (
          <button
            onClick={signOut}
            className="ml-auto text-sm text-muted transition hover:text-foreground"
          >
            Sign out
          </button>
        )}
      </nav>
    </header>
  );
}
