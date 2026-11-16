"use client";
import {QueryClient, QueryClientProvider} from "@tanstack/react-query";
import {usePathname, useRouter} from "next/navigation";
import {useEffect, useState} from "react";
import {Sidebar} from "@/components/sidebar";
import {getToken} from "@/lib/api";

const PUBLIC = ["/login", "/auth/callback"];

/** Everything except sign-in needs an AzuraCast session. */
function AuthGate({children}: {children: React.ReactNode}) {
  const path = usePathname();
  const router = useRouter();
  const isPublic = PUBLIC.some(p => path.startsWith(p));
  const [ready, setReady] = useState(false);
  useEffect(() => {
    if (!isPublic && !getToken()) router.replace("/login");
    else setReady(true);
  }, [isPublic, path, router]);
  if (isPublic) return <main className="min-h-screen p-5 md:p-8">{children}</main>;
  if (!ready) return null;
  return <div className="min-h-screen md:grid md:grid-cols-[240px_1fr]"><Sidebar/><main className="min-w-0 p-5 md:p-8">{children}</main></div>;
}

export function Providers({children}: {children: React.ReactNode}) {
  const [client] = useState(() => new QueryClient({defaultOptions: {queries: {refetchInterval: 5000, retry: 1}}}));
  return <QueryClientProvider client={client}><AuthGate>{children}</AuthGate></QueryClientProvider>;
}
