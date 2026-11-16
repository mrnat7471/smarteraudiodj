"use client";

import {useState} from "react";
import {useQuery, useQueryClient} from "@tanstack/react-query";
import {Header} from "@/components/header";
import {MixPreview} from "@/components/mix-preview";
import {API, authHeaders, getJSON, sendJSON} from "@/lib/api";

type Settings = {
  enabled: boolean; every_n_songs: number; max_per_hour: number; target_length_seconds: number; context: string;
  word_budget: number; links_last_hour: number; elevenlabs_configured: boolean;
};
type Link = {
  id: string; created_at: string; status: string; automatic: boolean; error: string; previous: string | null; next: string | null;
  text: string | null; audio_url: string | null; duration: string | null; voice_provider: string | null; credits: number | null; queue_position: number | null;
};
type Test = {text: string; presenter: string; previous: string | null; next: string; word_count: number; estimated_seconds: number; word_budget: number; credits_estimate: number};

const MEDIA = API.replace(/\/api\/?$/, "");
const STATUS: Record<string, string> = {queued: "In the queue", played: "Played", skipped: "Skipped", failed: "Not made", ready: "Ready"};

export default function AIDJ() {
  const client = useQueryClient();
  const settings = useQuery({queryKey: ["link-settings"], queryFn: () => getJSON<Settings>("/links/settings/")});
  const links = useQuery({queryKey: ["links"], queryFn: () => getJSON<Link[]>("/links/")});
  const [message, setMessage] = useState<{text: string; error?: boolean} | null>(null);
  const [busy, setBusy] = useState("");
  const [test, setTest] = useState<Test | null>(null);

  async function run(label: string, work: () => Promise<string>) {
    setBusy(label); setMessage(null);
    try { setMessage({text: await work()}); } catch (e) { setMessage({text: e instanceof Error ? e.message : String(e), error: true}); }
    finally { setBusy(""); ["link-settings", "links", "queue", "elevenlabs-usage", "openai-usage"].forEach(k => client.invalidateQueries({queryKey: [k]})); }
  }
  const values = (form: FormData) => ({
    enabled: form.get("enabled") === "on",
    every_n_songs: Number(form.get("every_n_songs")),
    max_per_hour: Number(form.get("max_per_hour")),
    target_length_seconds: Number(form.get("target_length_seconds")),
    context: String(form.get("context") ?? ""),
  });
  const save = (form: FormData) => void run("save", async () => {
    await sendJSON("/links/settings/", values(form), "PATCH");
    return "AI DJ settings saved.";
  });
  const testScript = (form: FormData) => void run("test", async () => {
    setTest(null);
    setTest(await sendJSON<Test>("/links/test/", {settings: values(form)}));
    return "Script written by ChatGPT for the next two songs. Nothing was voiced or queued.";
  });
  const makeNow = () => run("make", async () => {
    const link = await sendJSON<Link>("/links/make-now/", {});
    return `Link made for ${link.previous} → ${link.next} and added to the queue (position ${link.queue_position}).`;
  });
  const remove = (link: Link) => run(`del-${link.id}`, async () => {
    const r = await fetch(`${API}/links/${link.id}/`, {method: "DELETE", headers: authHeaders()});
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "Could not delete the link.");
    return "Link removed.";
  });

  const s = settings.data;
  // Links per hour: the hourly cap, or how often they are due with ~3.5-minute
  // songs, whichever is lower. ~15 credits per second of speech.
  const linksPerHour = s ? Math.min(s.max_per_hour, 60 / (3.5 * s.every_n_songs)) : 0;
  const creditsPerHour = s ? Math.round(linksPerHour * s.target_length_seconds * 15) : 0;

  return <>
    <Header eyebrow="Presenter" title="AI DJ"
      description="ChatGPT writes what your main DJ says between two songs, ElevenLabs voices it, and it is mixed over the end of one song into the next song's vocals."/>
    {message && <div className={`mb-4 text-sm ${message.error ? "text-amber" : "text-cyan"}`}>{message.text}</div>}
    {s && !s.elevenlabs_configured && <div className="card mb-4 text-sm text-amber">ElevenLabs is not set up, so automatic links are paused (the placeholder voice is never put on air). Add a key in Settings.</div>}

    {s && <form action={save} className="card" key={JSON.stringify(s)}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <label className="flex items-center gap-3 text-base font-semibold">
          <input type="checkbox" name="enabled" defaultChecked={s.enabled} className="h-4 w-4 accent-cyan-400"/> Automatic AI DJ links
        </label>
        <span className="pill">{s.links_last_hour} in the last hour (max {s.max_per_hour})</span>
      </div>
      <div className="mt-4 grid gap-3 sm:grid-cols-3">
        <label className="block text-xs text-slate-400">Every … songs
          <input className="input mt-2" type="number" name="every_n_songs" min="1" max="20" defaultValue={s.every_n_songs} required/></label>
        <label className="block text-xs text-slate-400">Maximum per hour
          <input className="input mt-2" type="number" name="max_per_hour" min="1" max="30" defaultValue={s.max_per_hour} required/></label>
        <label className="block text-xs text-slate-400">Script length (seconds, about {s.word_budget} words)
          <input className="input mt-2" type="number" name="target_length_seconds" min="5" max="60" defaultValue={s.target_length_seconds} required/></label>
      </div>
      <label className="mt-4 block text-xs text-slate-400">Context for ChatGPT: what to say and how
        <textarea className="input mt-2 min-h-32" name="context" defaultValue={s.context}/>
      </label>
      <p className="mt-1 text-xs text-slate-500">Placeholders filled in for each link: {"{station}"}, {"{previous_artist}"}, {"{previous_title}"}, {"{next_artist}"}, {"{next_title}"}. The script only uses the song names it is given and never invents facts. Links take the place of the jingle at that point.</p>
      <div className="mt-4 flex flex-wrap gap-2">
        <button className="btn btn-primary" disabled={!!busy}>{busy === "save" ? "Saving…" : "Save"}</button>
        <button className="btn" type="submit" formAction={testScript} disabled={!!busy}>{busy === "test" ? "Writing…" : "Test script"}</button>
        <button className="btn" type="button" onClick={makeNow} disabled={!!busy}>{busy === "make" ? "Making…" : "Make one now"}</button>
      </div>
      <p className="mt-2 text-xs text-slate-500">Test script writes the text for the next two songs with the values above (saved or not); nothing is voiced. Make one now writes, voices and queues a link for the next open transition. At most about {creditsPerHour.toLocaleString()} ElevenLabs credits an hour at these settings.</p>
    </form>}

    {test && <div className="card mt-4">
      <div className="label">Script test · {test.previous ?? "start"} → {test.next}</div>
      <p className="mt-3 text-lg leading-relaxed">{test.text}</p>
      <p className="mt-2 text-xs text-slate-500">{test.presenter} · {test.word_count} words (budget {test.word_budget}) · about {test.estimated_seconds}s · ≈ {test.credits_estimate} ElevenLabs credits to voice</p>
    </div>}

    <div className="card mt-4">
      <div className="label">Recent links</div>
      {!links.data?.length && <p className="mt-3 text-sm text-slate-500">No links yet.</p>}
      {links.data?.map(link => <div key={link.id} className="mt-3 border-t border-line pt-3">
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
          <span className="text-slate-300">{link.previous ?? "—"} <span className="text-slate-500">→</span> {link.next ?? "—"}</span>
          <span className="pill">{STATUS[link.status] ?? link.status}{link.queue_position && link.status === "queued" ? ` · #${link.queue_position}` : ""}{link.automatic ? "" : " · manual"}</span>
        </div>
        {link.text && <p className="mt-2">{link.text}</p>}
        {link.error && <p className="mt-1 text-xs text-amber">{link.error}</p>}
        <div className="mt-2 flex flex-wrap items-center gap-3 text-xs text-slate-500">
          <span>{new Date(link.created_at).toLocaleString()}</span>
          {link.duration && <span>{Number(link.duration).toFixed(1)}s · {link.voice_provider === "elevenlabs" ? "ElevenLabs" : "placeholder voice"}</span>}
          {link.credits != null && <span>≈ {link.credits} credits</span>}
          {link.audio_url && <audio controls preload="none" className="h-8" src={`${MEDIA}${link.audio_url}`}/>}
          {["queued", "ready", "failed", "skipped"].includes(link.status) && <button className="btn" disabled={!!busy} onClick={() => remove(link)}>Remove</button>}
        </div>
        {link.audio_url && <div className="mt-2"><MixPreview kind="link" id={link.id}/></div>}
      </div>)}
    </div>
  </>;
}
