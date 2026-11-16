"use client";

import {useState} from "react";
import {useQuery, useQueryClient} from "@tanstack/react-query";
import {Header} from "@/components/header";
import {API, authHeaders, getJSON, sendJSON} from "@/lib/api";

type Choice = {id: string; name: string; duration: number; folder: string};
type AdBreak = {id: string; created_at: string; scheduled_for: string | null; automatic: boolean; status: string;
  adverts: {name: string; duration: number}[]; before_song: string; error: string};
type Adverts = {
  schedule_enabled: boolean; schedule_mode: "times" | "interval"; schedule_minutes: string; schedule_interval_minutes: number;
  schedule_start_time: string; schedule_end_time: string; schedule_days: string;
  opening_jingle: string | null; closing_jingle: string | null; announce: boolean;
  adverts: {id: string; name: string; duration: number; path: string}[]; break_seconds: number; next_order: string[];
  jingle_choices: Choice[];
  next_break: {scheduled_for: string; timezone: string; estimated_air_time?: string; before_song?: string} | null;
  breaks: AdBreak[];
};

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const clock = (iso: string) => new Date(iso).toLocaleString([], {weekday: "short", hour: "2-digit", minute: "2-digit"});
const mmss = (s: number) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;
const STATUS: Record<string, string> = {queued: "In the queue", "on air": "On air", played: "Played", removed: "Removed", failed: "Not queued", skipped: "Skipped"};

export default function AdvertsPage() {
  const client = useQueryClient();
  const data = useQuery({queryKey: ["adverts"], queryFn: () => getJSON<Adverts>("/adverts/"), refetchInterval: 30000});
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState<{text: string; error?: boolean} | null>(null);
  const [mode, setMode] = useState<"times" | "interval" | null>(null);
  const d = data.data;

  async function run(label: string, work: () => Promise<string>) {
    setBusy(label); setMessage(null);
    try { setMessage({text: await work()}); }
    catch (e) { setMessage({text: e instanceof Error ? e.message : String(e), error: true}); }
    finally { setBusy(""); ["adverts", "queue"].forEach(k => client.invalidateQueries({queryKey: [k]})); }
  }

  const save = (form: FormData) => void run("save", async () => {
    const m = String(form.get("schedule_mode"));
    await sendJSON("/adverts/", {
      schedule_enabled: form.get("schedule_enabled") === "on",
      schedule_mode: m,
      ...(m === "times" ? {schedule_minutes: String(form.get("schedule_minutes") ?? "")}
        : {schedule_interval_minutes: Number(form.get("schedule_interval_minutes"))}),
      schedule_start_time: String(form.get("schedule_start_time")),
      schedule_end_time: String(form.get("schedule_end_time")),
      schedule_days: DAYS.map((_, i) => form.get(`day${i}`) === "on" ? String(i) : "").join(""),
      opening_jingle: String(form.get("opening_jingle") || "") || null,
      closing_jingle: String(form.get("closing_jingle") || "") || null,
      announce: form.get("announce") === "on",
    }, "PATCH");
    return "Advert settings saved.";
  });
  const breakNow = () => run("now", async () => {
    const r = await sendJSON<{before_song: string; adverts: {name: string}[]}>("/adverts/break-now/", {});
    return `Ad break of ${r.adverts.length} advert${r.adverts.length === 1 ? "" : "s"} queued before ${r.before_song}.`;
  });
  const remove = (b: AdBreak) => run(`del-${b.id}`, async () => {
    const r = await fetch(`${API}/adverts/breaks/${b.id}/`, {method: "DELETE", headers: authHeaders()});
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "Could not remove the break.");
    return "Ad break removed from the queue.";
  });

  if (!d) return <Header eyebrow="Revenue" title="Adverts" description="Scheduled ad breaks from AzuraCast's Adverts folder."/>;
  const current = mode ?? d.schedule_mode;
  const next = d.next_break;
  const jingleSelect = (name: string, label: string, value: string | null) =>
    <label className="block text-xs text-slate-400">{label}
      <select className="input mt-2" name={name} defaultValue={value ?? ""}>
        <option value="">None</option>
        {["Non-rotation jingles", "Jingles", "Beds"].map(folder => <optgroup key={folder} label={folder}>
          {d.jingle_choices.filter(j => j.folder === folder).map(j => <option key={j.id} value={j.id}>{j.name} ({j.duration.toFixed(0)}s)</option>)}
        </optgroup>)}
      </select></label>;

  return <>
    <Header eyebrow="Revenue" title="Adverts"
      description="Every advert in AzuraCast's Adverts folder plays in each break, back to back with hard cuts. Optional jingles before and after mix with the songs."/>
    {message && <div className={`mb-4 text-sm ${message.error ? "text-amber" : "text-cyan"}`}>{message.text}</div>}

    <div className="grid gap-4 lg:grid-cols-3">
      <form action={save} className="card lg:col-span-2" key={JSON.stringify([d.schedule_enabled, d.schedule_mode, d.schedule_minutes, d.schedule_interval_minutes, d.opening_jingle, d.closing_jingle, d.announce, d.schedule_days, d.schedule_start_time, d.schedule_end_time])}>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <label className="flex items-center gap-3 text-base font-semibold">
            <input type="checkbox" name="schedule_enabled" defaultChecked={d.schedule_enabled} className="h-4 w-4 accent-cyan-400"/> Scheduled ad breaks
          </label>
          {d.schedule_enabled && next && <span className="pill">Next: {clock(next.scheduled_for)}{next.estimated_air_time ? ` · airs ≈ ${clock(next.estimated_air_time)} before ${next.before_song}` : ""}</span>}
        </div>
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <label className="block text-xs text-slate-400">When
            <select className="input mt-2" name="schedule_mode" value={current} onChange={e => setMode(e.target.value as "times" | "interval")}>
              <option value="times">At minutes past the hour</option>
              <option value="interval">Every N minutes</option>
            </select></label>
          {current === "times"
            ? <label className="block text-xs text-slate-400">Minutes past each hour
                <input className="input mt-2" name="schedule_minutes" defaultValue={d.schedule_minutes} placeholder="0, 20, 40" required/></label>
            : <label className="block text-xs text-slate-400">Every (minutes)
                <input className="input mt-2" type="number" min="5" max="240" name="schedule_interval_minutes" defaultValue={d.schedule_interval_minutes} required/></label>}
          <label className="block text-xs text-slate-400">From
            <input className="input mt-2" type="time" name="schedule_start_time" defaultValue={d.schedule_start_time.slice(0, 5)} required/></label>
          <label className="block text-xs text-slate-400">Until
            <input className="input mt-2" type="time" name="schedule_end_time" defaultValue={d.schedule_end_time.slice(0, 5)} required/></label>
        </div>
        <div className="mt-3 flex flex-wrap gap-3 text-sm text-slate-300">
          {DAYS.map((day, i) => <label key={day} className="flex items-center gap-1.5"><input type="checkbox" name={`day${i}`} defaultChecked={d.schedule_days.includes(String(i))} className="accent-cyan-400"/>{day}</label>)}
        </div>
        <div className="mt-4 grid gap-3 sm:grid-cols-2">
          {jingleSelect("opening_jingle", "Jingle at the start (mixed over the end of the song before)", d.opening_jingle)}
          {jingleSelect("closing_jingle", "Jingle at the end (mixed into the next song's intro)", d.closing_jingle)}
        </div>
        <label className="mt-3 flex items-center gap-2 text-sm">
          <input type="checkbox" name="announce" defaultChecked={d.announce} className="h-4 w-4 accent-cyan-400"/>
          Send advert titles to AzuraCast (logs each play, for proof of broadcast)</label>
        <p className="mt-3 text-xs text-slate-500">Times are in the station&apos;s timezone{next ? ` (${next.timezone})` : ""}; From = Until means all day, Until earlier than From runs overnight.
          A break goes in at the song change nearest each time, about 15 minutes ahead, never cutting a song. It replaces an automatic jingle or AI DJ link there; it avoids song changes that already have traffic or shoutouts.</p>
        <div className="mt-4 flex flex-wrap gap-2">
          <button className="btn btn-primary" disabled={!!busy}>{busy === "save" ? "Saving…" : "Save"}</button>
          <button className="btn" type="button" disabled={!!busy || !d.adverts.length} onClick={breakNow}>{busy === "now" ? "Queuing…" : "Ad break at the next song change"}</button>
        </div>
      </form>

      <div className="card">
        <div className="label">Adverts folder</div>
        {!d.adverts.length && <p className="mt-3 text-sm text-amber">No adverts found. Put them in a folder called &ldquo;Adverts&rdquo; in AzuraCast&apos;s media; they are picked up within 5 minutes.</p>}
        <ul className="mt-3 space-y-1 text-sm">
          {d.adverts.map(a => <li key={a.id} className="flex justify-between gap-3"><span className="truncate" title={a.path}>{a.name}</span><span className="font-mono text-slate-400">{mmss(a.duration)}</span></li>)}
        </ul>
        {!!d.adverts.length && <p className="mt-3 text-xs text-slate-500">Each break plays all {d.adverts.length} ({mmss(d.break_seconds)} of adverts). The starting advert rotates every break; next order: {d.next_order.join(" → ")}.</p>}
      </div>
    </div>

    <div className="card mt-4">
      <div className="label">Recent breaks</div>
      {!d.breaks.length && <p className="mt-3 text-sm text-slate-500">No ad breaks yet.</p>}
      {d.breaks.map(b => <div key={b.id} className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-3 text-sm">
        <div>
          <div>{b.scheduled_for ? `Scheduled ${clock(b.scheduled_for)}` : "Added by hand"} {b.before_song && <span className="text-slate-400">· before {b.before_song}</span>}</div>
          <div className="text-xs text-slate-500">{b.adverts.map(a => a.name).join(" → ") || b.error}</div>
        </div>
        <div className="flex items-center gap-2">
          <span className="pill">{STATUS[b.status] ?? b.status}</span>
          {b.status === "queued" && <button className="btn" disabled={!!busy} onClick={() => remove(b)}>Remove</button>}
        </div>
      </div>)}
    </div>
  </>;
}
