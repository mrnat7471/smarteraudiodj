"use client";

import {useState} from "react";
import {useQuery, useQueryClient} from "@tanstack/react-query";
import {Header} from "@/components/header";
import {MixPreview} from "@/components/mix-preview";
import {API, authHeaders, getJSON, sendJSON} from "@/lib/api";

type Check = {field: string; flagged: boolean; categories: string[]; scores: Record<string, number>};
type Shoutout = {
  id: string;
  created_at: string;
  name: string;
  message: string;
  status: "pending" | "rejected" | "failed" | "scripted" | "voiced" | "queued" | "waiting";
  moderation: {stage?: string; checks?: Check[]};
  provider: string;
  error: string;
  script_text: string | null;
  presenter: string | null;
  audio_url: string | null;
  duration: string | null;
  voice_provider: string | null;
  credits_estimate: {credits: number; characters: number; model: string; charged: number | null} | null;
  queue_position: number | null;
  queue_status: string | null;
  batch: string | null;
  batch_names: string[] | null;
};
type Settings = {target_length_seconds: number; prompt: string; auto_enabled: boolean; batch_size: number; max_wait_minutes: number; waiting: number; send_by: string | null};

const mediaBase = API.replace(/\/api\/?$/, "");
const MAX_MESSAGE = 500;

const STATUS_TEXT: Record<Shoutout["status"], string> = {
  pending: "Checking…",
  rejected: "Rejected by moderation",
  failed: "Not generated",
  scripted: "Script ready",
  voiced: "Audio ready",
  queued: "In the queue",
  waiting: "Waiting for the batch",
};

function ModerationSummary({shoutout}: {shoutout: Shoutout}) {
  const checks = shoutout.moderation?.checks ?? [];
  const flagged = checks.filter(c => c.flagged);
  if (flagged.length) {
    return <p className="mt-2 text-sm text-amber">
      Flagged: {flagged.map(c => `${c.field} (${c.categories.join(", ")})`).join("; ")}. Nothing was sent to ChatGPT{flagged.some(c => c.field === "script" || c.field === "edited script") ? " beyond the flagged script" : ""}.
    </p>;
  }
  if (!checks.length) return null;
  return <p className="mt-2 text-xs text-slate-500">Moderation passed: {checks.map(c => c.field).join(", ")}.</p>;
}

function ShoutoutCard({shoutout, busy, run}: {shoutout: Shoutout; busy: string | null; run: (label: string, work: () => Promise<string>) => Promise<boolean>}) {
  const [text, setText] = useState(shoutout.script_text ?? "");
  const editable = shoutout.status === "scripted" || shoutout.status === "voiced";
  const edited = text.trim() !== (shoutout.script_text ?? "").trim();
  const estimate = shoutout.credits_estimate;

  return <div className="card">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div>
        <div className="text-lg font-semibold">{shoutout.name}</div>
        <p className="mt-1 text-sm text-slate-300">“{shoutout.message}”</p>
        <div className="mt-1 text-xs text-slate-500">{new Date(shoutout.created_at).toLocaleString()}</div>
        {shoutout.batch_names && shoutout.batch_names.length > 1 && <div className="mt-1 text-xs text-cyan">One link with {shoutout.batch_names.join(", ")}</div>}
      </div>
      <span className="pill"><span className={shoutout.status === "queued" ? "dot" : ""}/>{STATUS_TEXT[shoutout.status]}{shoutout.queue_position ? ` · #${shoutout.queue_position}` : ""}</span>
    </div>
    <ModerationSummary shoutout={shoutout}/>
    {shoutout.error && <p className="mt-2 text-sm text-amber">{shoutout.error}</p>}

    {shoutout.script_text !== null && <div className="mt-4">
      <label className="block text-xs text-slate-400">Script for {shoutout.presenter}{editable ? " (you can edit it; edits are moderated again)" : ""}
        <textarea className="input mt-2 min-h-24 text-base" value={text} readOnly={!editable} onChange={event => setText(event.target.value)}/>
      </label>
      {estimate && <p className="mt-1 text-xs text-slate-500">
        ≈ {estimate.credits.toLocaleString()} ElevenLabs credits est. ({estimate.characters.toLocaleString()} chars, {estimate.model}){estimate.charged != null ? ` · ElevenLabs charged ${estimate.charged.toLocaleString()}` : ""}
      </p>}
    </div>}

    <div className="mt-4 flex flex-wrap items-center gap-2">
      {shoutout.status === "failed" && <button className="btn btn-primary" disabled={!!busy}
        onClick={() => run(`retry-${shoutout.id}`, async () => {
          const result = await sendJSON<Shoutout>(`/shoutouts/${shoutout.id}/retry/`, {});
          return result.status === "scripted" ? "Moderation passed and the script is ready." : STATUS_TEXT[result.status];
        })}>{busy === `retry-${shoutout.id}` ? "Retrying…" : "Retry"}</button>}
      {editable && <button className="btn btn-primary" disabled={!!busy || !text.trim()}
        onClick={() => run(`voice-${shoutout.id}`, async () => {
          const result = await sendJSON<Shoutout>(`/shoutouts/${shoutout.id}/voice/`, edited ? {script_text: text} : {});
          return `Audio made for ${result.name} (${Number(result.duration || 0).toFixed(1)}s).`;
        })}>{busy === `voice-${shoutout.id}` ? "Making audio…" : shoutout.status === "voiced" && !edited ? "Remake audio" : "Make audio"}</button>}
      {shoutout.audio_url && <audio controls preload="none" className="h-9" src={`${mediaBase}${shoutout.audio_url}`}/>}
      {shoutout.audio_url && <span className="text-xs text-slate-500">{Number(shoutout.duration || 0).toFixed(1)}s · {shoutout.voice_provider === "elevenlabs" ? "ElevenLabs voice" : "Placeholder voice (ElevenLabs not configured)"}</span>}
      {shoutout.status === "voiced" && !edited && <button className="btn" disabled={!!busy}
        onClick={() => run(`queue-${shoutout.id}`, async () => {
          const result = await sendJSON<{shoutout: Shoutout}>(`/shoutouts/${shoutout.id}/queue/`, {});
          return `Shoutout for ${result.shoutout.name} added at position ${result.shoutout.queue_position}; it will be mixed into the next song transition.`;
        })}>{busy === `queue-${shoutout.id}` ? "Adding…" : "Add to queue"}</button>}
      <button className="btn ml-auto" disabled={!!busy}
        onClick={() => run(`delete-${shoutout.id}`, async () => {
          const response = await fetch(`${API}/shoutouts/${shoutout.id}/`, {method: "DELETE", credentials: "include", headers: authHeaders()});
          if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || "Could not delete the shoutout.");
          return shoutout.batch_names && shoutout.batch_names.length > 1 ? `The link for ${shoutout.batch_names.join(", ")} was deleted.` : `Shoutout for ${shoutout.name} deleted.`;
        })}>{shoutout.batch_names && shoutout.batch_names.length > 1 ? `Delete link (all ${shoutout.batch_names.length})` : "Delete"}</button>
    </div>
    {shoutout.audio_url && !edited && <div className="mt-3"><MixPreview kind="shoutout" id={shoutout.id}/></div>}
  </div>;
}

export default function Shoutouts() {
  const client = useQueryClient();
  const list = useQuery({queryKey: ["shoutouts"], queryFn: () => getJSON<Shoutout[]>("/shoutouts/")});
  const settings = useQuery({queryKey: ["shoutout-settings"], queryFn: () => getJSON<Settings>("/shoutouts/settings/")});
  const [message, setMessage] = useState<{text: string; error?: boolean} | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [draft, setDraft] = useState("");

  async function run(label: string, work: () => Promise<string>) {
    setBusy(label);
    setMessage(null);
    try {
      setMessage({text: await work()});
      return true;
    } catch (error) {
      setMessage({text: error instanceof Error ? error.message : String(error), error: true});
      return false;
    } finally {
      setBusy(null);
      client.invalidateQueries({queryKey: ["shoutouts"]});
      client.invalidateQueries({queryKey: ["queue"]});
      client.invalidateQueries({queryKey: ["elevenlabs-usage"]});
    }
  }

  const submit = (form: FormData) => void run("submit", async () => {
    const result = await sendJSON<Shoutout>("/shoutouts/", {name: String(form.get("name")), message: String(form.get("message"))});
    if (result.status === "scripted") setDraft("");
    if (result.status === "rejected") throw new Error(`Rejected by moderation. Nothing was generated for ${result.name}.`);
    if (result.status === "failed") throw new Error(result.error);
    client.invalidateQueries({queryKey: ["shoutout-settings"]});
    if (result.status === "waiting") return `Moderation passed. ${result.name}'s shoutout is waiting; it is made and queued automatically when the batch is complete.`;
    return `Moderation passed and ChatGPT wrote the script for ${result.name}. Review it below.`;
  });

  const saveSettings = (form: FormData) => void run("settings", async () => {
    await sendJSON("/shoutouts/settings/", {target_length_seconds: Number(form.get("target_length_seconds")), prompt: String(form.get("prompt") ?? ""),
      auto_enabled: form.get("auto_enabled") === "on", batch_size: Number(form.get("batch_size")),
      max_wait_minutes: Number(form.get("max_wait_minutes"))}, "PATCH");
    client.invalidateQueries({queryKey: ["shoutout-settings"]});
    return "Shoutout settings saved.";
  });

  const sendNow = () => void run("send-now", async () => {
    const result = await sendJSON<{queued: Shoutout[]}>("/shoutouts/send-now/", {});
    client.invalidateQueries({queryKey: ["shoutout-settings"]});
    const first = result.queued[0];
    return `Made one link for ${(first?.batch_names ?? []).join(", ")} and queued it at position ${first?.queue_position}.`;
  });
  const auto = settings.data?.auto_enabled;

  return <>
    <Header eyebrow="Listeners" title="Shoutouts"
      description="Listener messages are checked by OpenAI moderation first, then ChatGPT writes a shoutout for the main DJ, mixed into the next song transition like a jingle."/>
    {message && <div className={`mb-4 text-sm ${message.error ? "text-amber" : "text-cyan"}`}>{message.text}</div>}

    <div className="grid gap-4 lg:grid-cols-3">
      <form action={submit} className="card lg:col-span-2">
        <div className="label">New shoutout</div>
        <label className="mt-4 block text-xs text-slate-400">Listener&apos;s name
          <input className="input mt-2" name="name" maxLength={60} required placeholder="e.g. Sam"/>
        </label>
        <label className="mt-3 block text-xs text-slate-400">Their message
          <textarea className="input mt-2 min-h-28" name="message" maxLength={MAX_MESSAGE} required value={draft}
            onChange={event => setDraft(event.target.value)} placeholder="e.g. Driving the A1 all night, say hi to everyone at the depot!"/>
        </label>
        <div className="mt-1 text-right text-xs text-slate-500">{draft.length}/{MAX_MESSAGE}</div>
        <button className="btn btn-primary mt-2" disabled={!!busy}>{busy === "submit" ? "Checking…" : auto ? "Check & add" : "Check & write script"}</button>
        <p className="mt-2 text-xs text-slate-500">{auto
          ? "Automatic: free OpenAI moderation of the name and message, then it waits for its batch. When the batch is complete ChatGPT writes one link for all of them (moderated again), ElevenLabs voices it, and it goes in front of the first song the engine has not reserved."
          : "Step 1: free OpenAI moderation of the name and message. Step 2: ChatGPT writes the script, which is moderated too. Nothing is voiced or queued until you choose to."}</p>
      </form>

      {settings.data && <form action={saveSettings} className="card" key={JSON.stringify(settings.data)}>
        <div className="label">Settings</div>
        <label className="mt-4 flex items-center gap-2 text-sm font-semibold">
          <input type="checkbox" name="auto_enabled" defaultChecked={settings.data.auto_enabled} className="h-4 w-4 accent-cyan-400"/> Automatic shoutouts</label>
        <label className="mt-3 block text-xs text-slate-400">Shoutouts per link (wait for this many, then do them together)
          <input className="input mt-2" name="batch_size" type="number" min="1" max="6" defaultValue={settings.data.batch_size} required/>
        </label>
        <label className="mt-3 block text-xs text-slate-400">Send anyway after (minutes; 0 = always wait for a full batch)
          <input className="input mt-2" name="max_wait_minutes" type="number" min="0" max="240" defaultValue={settings.data.max_wait_minutes} required/>
        </label>
        <label className="mt-3 block text-xs text-slate-400">Length per shoutout (seconds; a link of 3 is about 3×)
          <input className="input mt-2" name="target_length_seconds" type="number" min="8" max="60" defaultValue={settings.data.target_length_seconds} required/>
        </label>
        <label className="mt-3 block text-xs text-slate-400">Extra instructions for ChatGPT
          <textarea className="input mt-2 min-h-24" name="prompt" defaultValue={settings.data.prompt} placeholder="e.g. Keep it upbeat and mention the station name."/>
        </label>
        <button className="btn mt-3" disabled={!!busy}>Save</button>
      </form>}
    </div>

    {settings.data && (settings.data.waiting > 0 || auto) && <div className="card mt-4 flex flex-wrap items-center justify-between gap-3">
      <span className="text-sm">{auto
        ? <><b>{settings.data.waiting}</b> of {settings.data.batch_size} waiting{settings.data.waiting >= settings.data.batch_size ? " · being made now"
            : settings.data.send_by ? ` · sent anyway at ${new Date(settings.data.send_by).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"})} if no more arrive` : ""}</>
        : <><b>{settings.data.waiting}</b> waiting from automatic mode (switched off)</>}</span>
      {settings.data.waiting > 0 && <button className="btn btn-primary" disabled={!!busy} onClick={sendNow}>{busy === "send-now" ? "Making link…" : "Send now"}</button>}
    </div>}

    <div className="mt-4 space-y-4">
      {list.data?.length === 0 && <div className="card text-sm text-slate-500">No shoutouts yet.</div>}
      {list.data?.map(shoutout => <ShoutoutCard key={`${shoutout.id}-${shoutout.status}-${shoutout.script_text}`} shoutout={shoutout} busy={busy} run={run}/>)}
    </div>
  </>;
}
