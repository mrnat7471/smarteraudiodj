"use client";

import {useState} from "react";
import {useQuery, useQueryClient} from "@tanstack/react-query";
import {Header} from "@/components/header";
import {getJSON, sendJSON} from "@/lib/api";

type Feature = {key: string; label: string; per_month: number; openai_usd_each: number; credits_each: number;
  openai_usd_month: number; credits_month: number; basis: string};
type Pacing = "no budget" | "on track" | "paced" | "used" | "payg";
export type Budget = {
  period: {start: string; end: string; elapsed: number; days: number};
  budget: {openai_monthly_usd: number | null; elevenlabs_monthly_credits: number | null; openai_payg: boolean; elevenlabs_payg: boolean};
  spent: {openai_usd: number; elevenlabs_credits: number};
  full_month: {openai_usd: number; elevenlabs_credits: number};
  projected: {openai_usd: number; elevenlabs_credits: number};
  features: Feature[];
  pacing: {openai: Pacing; elevenlabs: Pacing};
  suggestions: string[];
};

const PACING: Record<Pacing, [string, string]> = {
  "no budget": ["No budget set", "text-slate-400"],
  "on track": ["On track", "text-cyan"],
  "paced": ["Pacing: automatic items held back", "text-amber"],
  "used": ["Budget used: paid calls stopped", "text-amber"],
  "payg": ["Over budget: pay-as-you-go", "text-amber"],
};
const usd = (v: number) => `$${v.toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2})}`;
const credits = (v: number) => `${Math.round(v).toLocaleString()} credits`;

function Meter({used, limit, elapsed}: {used: number; limit: number | null; elapsed: number}) {
  if (!limit) return null;
  const pct = Math.min(100, (used / limit) * 100);
  return <div className="relative mt-3 h-2 rounded-full bg-white/10" title={`${pct.toFixed(0)}% used, ${(elapsed * 100).toFixed(0)}% of the month gone`}>
    <div className={`h-2 rounded-full ${used > limit * elapsed + limit / 30 ? "bg-amber" : "bg-cyan"}`} style={{width: `${pct}%`}}/>
    <div className="absolute -top-1 h-4 w-0.5 bg-white/60" style={{left: `${elapsed * 100}%`}}/>
  </div>;
}

export default function Costs() {
  const client = useQueryClient();
  const data = useQuery({queryKey: ["ai-budget"], queryFn: () => getJSON<Budget>("/ai/budget/"), refetchInterval: 60000});
  const [message, setMessage] = useState<{text: string; error?: boolean} | null>(null);
  const [busy, setBusy] = useState(false);
  const d = data.data;

  async function save(form: FormData) {
    setBusy(true); setMessage(null);
    try {
      await sendJSON("/ai/budget/", {
        openai_monthly_usd: String(form.get("openai_monthly_usd") ?? "").trim(),
        elevenlabs_monthly_credits: String(form.get("elevenlabs_monthly_credits") ?? "").trim(),
        openai_payg: form.get("openai_payg") === "on",
        elevenlabs_payg: form.get("elevenlabs_payg") === "on",
      }, "PATCH");
      setMessage({text: "Budgets saved."});
    } catch (e) { setMessage({text: e instanceof Error ? e.message : String(e), error: true}); }
    finally { setBusy(false); client.invalidateQueries({queryKey: ["ai-budget"]}); }
  }

  const month = d ? new Date(d.period.start).toLocaleDateString(undefined, {month: "long", year: "numeric"}) : "";
  return <>
    <Header eyebrow="Usage" title="Costs & budget"
      description="What the AI features cost each month, what your settings will need, and monthly budgets the system paces itself to."/>
    {message && <div className={`mb-4 text-sm ${message.error ? "text-amber" : "text-cyan"}`}>{message.text}</div>}
    {d && <>
      <div className="grid gap-4 md:grid-cols-2">
        {([["openai", "OpenAI", d.spent.openai_usd, d.budget.openai_monthly_usd, d.full_month.openai_usd, d.projected.openai_usd, usd],
           ["elevenlabs", "ElevenLabs", d.spent.elevenlabs_credits, d.budget.elevenlabs_monthly_credits, d.full_month.elevenlabs_credits, d.projected.elevenlabs_credits, credits]] as const)
          .map(([key, name, used, limit, full, projected, fmt]) => {
            const [label, colour] = PACING[d.pacing[key]];
            return <div key={key} className="card">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="label">{name} · {month}</div>
                <span className={`text-xs ${colour}`}>{label}</span>
              </div>
              <div className="mt-2 text-3xl font-black">{fmt(used)}</div>
              <div className="text-sm text-slate-400">{limit != null ? `of ${fmt(limit)} budget` : "spent this month"}</div>
              <Meter used={used} limit={limit} elapsed={d.period.elapsed}/>
              <div className="mt-3 grid grid-cols-2 gap-2 text-xs text-slate-400">
                <div>Your settings, full month<div className="text-base text-white">{fmt(full)}</div></div>
                <div>Projected by month end<div className={`text-base ${limit != null && projected > limit ? "text-amber" : "text-white"}`}>{fmt(projected)}</div></div>
              </div>
            </div>;
          })}
      </div>

      <form action={save} className="card mt-4" key={JSON.stringify(d.budget)}>
        <div className="label">Monthly budgets</div>
        <div className="mt-3 grid gap-4 sm:grid-cols-2">
          <div>
            <label className="block text-xs text-slate-400">OpenAI budget (USD per month, blank = no limit)
              <input className="input mt-2" name="openai_monthly_usd" inputMode="decimal" placeholder="e.g. 5.00"
                defaultValue={d.budget.openai_monthly_usd ?? ""}/></label>
            <label className="mt-2 flex items-center gap-2 text-sm">
              <input type="checkbox" name="openai_payg" defaultChecked={d.budget.openai_payg} className="h-4 w-4 accent-cyan-400"/>
              Pay-as-you-go: carry on once the budget is used</label>
          </div>
          <div>
            <label className="block text-xs text-slate-400">ElevenLabs budget (credits per month, blank = no limit)
              <input className="input mt-2" name="elevenlabs_monthly_credits" inputMode="numeric" placeholder="e.g. 100000"
                defaultValue={d.budget.elevenlabs_monthly_credits ?? ""}/></label>
            <label className="mt-2 flex items-center gap-2 text-sm">
              <input type="checkbox" name="elevenlabs_payg" defaultChecked={d.budget.elevenlabs_payg} className="h-4 w-4 accent-cyan-400"/>
              Pay-as-you-go: carry on once the budget is used</label>
          </div>
        </div>
        <button className="btn btn-primary mt-4" disabled={busy}>{busy ? "Saving…" : "Save budgets"}</button>
        <p className="mt-2 text-xs text-slate-500">The month runs from the 1st in the station's timezone. Automatic AI DJ links and scheduled traffic are paced:
          they only run while spending is within the budget's share of the month so far (plus one day), so the budget lasts to the end of the month.
          Once a budget is used, every paid call (manual ones too) stops until the 1st, unless pay-as-you-go is on. Moderation is free and never blocked.</p>
      </form>

      <div className="card mt-4">
        <div className="label">Suggestions</div>
        <ul className="mt-3 list-disc space-y-1 pl-5 text-sm">{d.suggestions.map(t => <li key={t}>{t}</li>)}</ul>
      </div>

      <div className="card mt-4 overflow-x-auto">
        <div className="label">Monthly estimate by feature</div>
        {!d.features.length && <p className="mt-3 text-sm text-slate-500">No AI features are switched on.</p>}
        {!!d.features.length && <table className="mt-3 w-full min-w-[640px] text-sm">
          <thead><tr className="text-left text-xs text-slate-500">
            <th className="py-2">Feature</th><th>Per month</th><th>OpenAI each</th><th>Credits each</th><th>OpenAI / month</th><th>Credits / month</th></tr></thead>
          <tbody>{d.features.map(f => <tr key={f.key} className="border-t border-line align-top">
            <td className="py-2">{f.label}<div className="text-xs text-slate-500">{f.basis}</div></td>
            <td>{f.per_month.toLocaleString()}</td><td>${f.openai_usd_each.toFixed(4)}</td><td>{f.credits_each.toLocaleString()}</td>
            <td>{usd(f.openai_usd_month)}</td><td>{f.credits_month.toLocaleString()}</td></tr>)}</tbody>
        </table>}
        <p className="mt-2 text-xs text-slate-500">Per-item costs come from your own history once there is some, otherwise from estimates (about 15 characters a second of speech; OpenAI prices from Settings).</p>
      </div>
    </>}
  </>;
}
