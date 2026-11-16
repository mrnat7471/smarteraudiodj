"use client";
import {useQuery} from "@tanstack/react-query";
import {LogIn} from "lucide-react";
import {API} from "@/lib/api";

type Config = {login_url: string; provider: string};

export default function Login() {
  const config = useQuery({queryKey: ["auth-config"], queryFn: async () => (await fetch(`${API}/auth/config/`)).json() as Promise<Config>, refetchInterval: false});
  return <div className="grid min-h-[80vh] place-items-center">
    <div className="card w-full max-w-sm text-center">
      <div className="text-2xl font-black tracking-tight">SMARTER<span className="text-cyan">audio</span>dj</div>
      <p className="mt-2 text-sm text-slate-400">Sign in with your AzuraCast account. You need permission to manage the station&apos;s broadcasting.</p>
      {config.data?.login_url
        ? <a className="btn btn-primary mt-6 inline-flex w-full items-center justify-center gap-2" href={config.data.login_url}><LogIn size={16}/>Sign in with AzuraCast</a>
        : <p className="mt-6 text-sm text-amber">{config.isLoading ? "Loading…" : "Sign-in with AzuraCast is not configured (AZURACAST_PUBLIC_URL)."}</p>}
    </div>
  </div>;
}
