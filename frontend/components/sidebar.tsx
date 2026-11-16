"use client";
import Link from "next/link";
import {usePathname} from "next/navigation";
import {useQuery} from "@tanstack/react-query";
import {Activity, AudioLines, BadgeDollarSign, Library, LogOut, Megaphone, Mic, PiggyBank, Radio, Settings, TrafficCone} from "lucide-react";
import {getJSON, signOut} from "@/lib/api";

const links = [
  ["/", "Overview", Radio],
  ["/music", "Music library", Library],
  ["/queue", "Live queue", AudioLines],
  ["/ai-dj", "AI DJ", Mic],
  ["/traffic", "Traffic", TrafficCone],
  ["/shoutouts", "Shoutouts", Megaphone],
  ["/adverts", "Adverts", BadgeDollarSign],
  ["/costs", "Costs & budget", PiggyBank],
  ["/settings", "Settings", Settings],
  ["/logs", "System log", Activity],
] as const;

export function Sidebar() {
  const path = usePathname();
  const me = useQuery({queryKey: ["me"], queryFn: () => getJSON<{name: string; email: string; via: string}>("/auth/me/"), refetchInterval: false});
  return <aside className="border-b border-line bg-[#0b1018]/95 p-5 md:min-h-screen md:border-b-0 md:border-r">
    <div className="mb-8">
      <div className="text-xl font-black tracking-tight">SMARTER<span className="text-cyan">audio</span>dj</div>
      <p className="mt-1 text-[10px] uppercase tracking-[.19em] text-slate-500">AutoDJ for AzuraCast</p>
    </div>
    <nav className="grid grid-cols-2 gap-1 md:block">
      {links.map(([href, label, Icon]) => <Link key={href} href={href}
        className={`mb-1 flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm ${path === href ? "bg-cyan/10 text-cyan" : "text-slate-400 hover:bg-white/5 hover:text-white"}`}>
        <Icon size={16}/>{label}
      </Link>)}
    </nav>
    <div className="mt-8 hidden border-t border-line pt-5 md:block">
      {me.data && <div className="mb-3 text-xs text-slate-400"><div className="font-semibold text-slate-200">{me.data.name}</div><div className="truncate">{me.data.email} · via {me.data.via}</div></div>}
      <button onClick={signOut} className="flex items-center gap-2 text-xs text-slate-500 hover:text-cyan"><LogOut size={14}/>Sign out</button>
    </div>
  </aside>;
}
