"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { isLoggedIn } from "@/lib/api";
import { Spinner } from "@/components/ui";

export default function Home() {
  const router = useRouter();

  useEffect(() => {
    router.replace(isLoggedIn() ? "/queue" : "/login");
  }, [router]);

  return (
    <div className="flex min-h-[60vh] items-center justify-center text-muted">
      <Spinner className="h-6 w-6" />
    </div>
  );
}
