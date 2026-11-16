"use client";
import {useQuery} from "@tanstack/react-query";
import {AlertTriangle, AudioLines, ExternalLink} from "lucide-react";
import {Header} from "@/components/header";
import {getJSON} from "@/lib/api";
import Link from "next/link";
import type {Budget} from "./costs/page";

type Item = {item_type: string; track_detail?: {artist: string; title: string}; playout_payload?: {artist?: string; title?: string}};
type Status = {station: {name: string; tagline: string}; current: Item | null; next: Item | null; queue_count: number; updated_at: string};
const AZURACAST = process.env.NEXT_PUBLIC_AZURACAST_URL || "http://localhost:8090";

const titleOf = (i?: Item | null) => i?.track_detail?.title || i?.playout_payload?.title || "";
const artistOf = (i?: Item | null) => i?.track_detail?.artist || i?.playout_payload?.artist || "";

export default function Overview() {
  const {data, error} = useQuery({queryKey: ["status"], queryFn: () => getJSON<Status>("/station/status/"), refetchInterval: 10000});
  return <>
    <Header eyebrow="Overview" title={data?.station.name || "SMARTERaudiodj"} description="AI credit, what plays next, and a shortcut to AzuraCast."/>
    {error && <div className="card mb-5 border-amber/40 text-amber"><AlertTriangle className="mr-2 inline" size={17}/>API unavailable: {String(error)}</div>}
    <section className="grid gap-4 lg:grid-cols-3">
      <OpenAICredit/>
      <ElevenLabsCredits/>
      <div className="card">
        <div className="label">Up next</div>
        <div className="mt-3 text-lg font-semibold">{titleOf(data?.next) || "Queue preparing"}</div>
        <div className="text-sm text-slate-400">{artistOf(data?.next) || "—"}</div>
        <div className="mt-4 text-xs text-slate-500">{data?.queue_count ?? 0} items queued</div>
        <a className="btn mt-4 inline-flex items-center gap-2" href={AZURACAST} target="_blank" rel="noreferrer">Open AzuraCast <ExternalLink size={14}/></a>
      </div>
    </section>
    <BudgetStrip/>
  </>;
}

function BudgetStrip() {
  const {data} = useQuery({queryKey: ["ai-budget"], queryFn: () => getJSON<Budget>("/ai/budget/"), refetchInterval: 60000});
  if (!data) return null;
  const part = (name: string, used: string, limit: string | null, state: string) =>
    <span>{name}: <b>{used}</b>{limit ? ` of ${limit}` : ""}{state !== "on track" && state !== "no budget" && <span className="text-amber"> · {state === "paced" ? "pacing" : state === "payg" ? "pay-as-you-go" : "budget used"}</span>}</span>;
  const b = data.budget;
  return <Link href="/costs" className="card mt-4 flex flex-wrap items-center gap-x-6 gap-y-1 text-sm hover:border-cyan/40">
    <span className="label">This month</span>
    {part("OpenAI", `$${data.spent.openai_usd.toFixed(2)}`, b.openai_monthly_usd != null ? `$${b.openai_monthly_usd.toFixed(2)}` : null, data.pacing.openai)}
    {part("ElevenLabs", `${data.spent.elevenlabs_credits.toLocaleString()} credits`, b.elevenlabs_monthly_credits != null ? b.elevenlabs_monthly_credits.toLocaleString() : null, data.pacing.elevenlabs)}
    <span className="text-slate-500">Settings need ≈ ${data.full_month.openai_usd.toFixed(2)} + {data.full_month.elevenlabs_credits.toLocaleString()} credits / month →</span>
  </Link>;
}

type OpenAIUsage = {
  configured: boolean; model: string; price_per_million: {input: number; output: number} | null;
  month: {cost_usd: number; calls: number; input_tokens: number; output_tokens: number};
  balance_usd: number | null; balance_set_at: string | null; spent_since_balance_usd: number | null;
  remaining_usd: number | null; average_call_usd: number | null; scripts_left: number | null;
};
const usd = (v: number) => v < 0.01 && v > 0 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`;

function OpenAICredit() {
  const {data, error} = useQuery({queryKey: ["openai-usage"], queryFn: () => getJSON<OpenAIUsage>("/ai/openai/usage/"), refetchInterval: 60000});
  return <div className="card">
    <div className="label">OpenAI credit</div>
    {error ? <p className="mt-3 text-sm text-slate-500">Log in as an operator to see usage.</p>
    : !data ? <p className="mt-3 text-sm text-slate-500">Loading…</p>
    : !data.configured ? <p className="mt-3 text-sm text-slate-500">Add an OpenAI key in Settings.</p>
    : <>
      {data.remaining_usd != null
        ? <div className="mt-3 flex items-end gap-2"><span className={`value ${data.remaining_usd < 1 ? "text-amber" : ""}`}>{usd(data.remaining_usd)}</span><span className="pb-1 text-xs text-slate-500">left</span></div>
        : <p className="mt-3 text-sm text-slate-400">Enter your OpenAI balance in Settings to see credit left.</p>}
      {data.scripts_left != null && <div className="mt-1 font-semibold text-cyan">≈ {data.scripts_left.toLocaleString()} scripts</div>}
      {data.balance_usd != null && data.remaining_usd != null && <div className="mt-3 h-1.5 overflow-hidden rounded bg-white/10"><div className="h-full bg-cyan" style={{width: `${Math.max(0, Math.min(100, (data.remaining_usd / data.balance_usd) * 100))}%`}}/></div>}
      <p className="mt-2 text-xs text-slate-500">This month: {usd(data.month.cost_usd)} · {data.month.calls} call{data.month.calls === 1 ? "" : "s"} · {(data.month.input_tokens + data.month.output_tokens).toLocaleString()} tokens</p>
      <p className="mt-1 text-xs text-slate-500">{data.model}{data.price_per_million ? ` · $${data.price_per_million.input}/$${data.price_per_million.output} per 1M tokens in/out` : " · set its price in Settings"}{data.balance_set_at ? ` · balance entered ${new Date(data.balance_set_at).toLocaleDateString()}` : ""}</p>
      <p className="mt-1 text-xs text-slate-600">Counts SMARTERaudiodj&apos;s own calls (moderation is free). OpenAI keys can&apos;t read the account balance.</p>
    </>}
  </div>;
}

type Usage={configured:boolean;tier?:string;credits_used?:number|null;credits_limit?:number|null;credits_remaining?:number|null;resets_at?:string|null;credits_per_minute?:number;minutes_left?:number|null;estimate_basis?:string;model?:string;error?:string|null};
function ElevenLabsCredits(){
  const {data,error,refetch,isFetching}=useQuery({queryKey:['elevenlabs-usage'],queryFn:()=>getJSON<Usage>('/ai/elevenlabs/usage/'),refetchInterval:60000});
  const pct=data?.credits_limit?Math.min(100,Math.round(100*(data.credits_used??0)/data.credits_limit)):0;
  return <div className="card">
    <div className="flex items-start justify-between"><div className="label">ElevenLabs credits</div><button className="text-xs text-slate-500 hover:text-cyan" disabled={isFetching} onClick={()=>refetch()}>{isFetching?'…':'Refresh'}</button></div>
    {error?<p className="mt-3 text-sm text-slate-500">Log in as an operator to see usage.</p>
    :!data?<p className="mt-3 text-sm text-slate-500">Loading…</p>
    :!data.configured?<p className="mt-3 text-sm text-slate-500">Add an ElevenLabs key in Settings.</p>
    :<>
      {data.credits_remaining!=null&&<div className="mt-3 flex items-end gap-2"><span className="value">{data.credits_remaining.toLocaleString()}</span><span className="pb-1 text-xs text-slate-500">credits left</span></div>}
      {data.minutes_left!=null&&<div className="mt-1 flex items-center gap-2 font-semibold text-cyan"><AudioLines size={16}/>≈ {data.minutes_left.toLocaleString()} min of speech</div>}
      {data.credits_limit!=null&&<div className="mt-3 h-1.5 overflow-hidden rounded bg-white/10"><div className="h-full bg-cyan" style={{width:`${pct}%`}}/></div>}
      <p className="mt-2 text-xs text-slate-500">{data.credits_used!=null&&data.credits_limit!=null?`${data.credits_used.toLocaleString()} of ${data.credits_limit.toLocaleString()} used`:''}{data.tier?` · ${data.tier}`:''}{data.resets_at?` · resets ${new Date(data.resets_at).toLocaleDateString()}`:''}</p>
      <p className="mt-1 text-xs text-slate-500">≈ {data.credits_per_minute?.toLocaleString()} credits/min ({data.estimate_basis}) · {data.model}</p>
      {data.error&&<p className="mt-2 text-xs text-amber">{data.error}</p>}
    </>}
  </div>;
}
