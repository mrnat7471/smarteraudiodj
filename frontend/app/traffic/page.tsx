"use client";

import {useState} from "react";
import {useQuery, useQueryClient} from "@tanstack/react-query";
import {Header} from "@/components/header";
import {MixPreview} from "@/components/mix-preview";
import {API, authHeaders, getJSON, sendJSON} from "@/lib/api";

type Source = {id: string; name: string; url: string; enabled: boolean; last_fetched_at: string | null; last_error: string};
type Choice = {id: string; name: string; role?: string; duration?: string};
type TrafficSettings = {
  prompt: string;
  target_length_seconds: number;
  intro_text: string;
  outro_text: string;
  reporter_voice_id: string;
  reporter_name: string;
  jingle_after: boolean;
  jingle_asset: string | null;
  main_dj: {id: string; name: string; voice_id: string};
  schedule_enabled: boolean;
  schedule_mode: "times" | "interval";
  schedule_minutes: string;
  schedule_interval_minutes: number;
  schedule_start_time: string;
  schedule_end_time: string;
  schedule_days: string;
  next_scheduled: {scheduled_for: string; timezone: string; estimated_air_time?: string; before_song?: string} | null;
  reporter: {name: string; voice_id: string; is_main_dj: boolean};
  jingle_choices: Choice[];
  bed_enabled: boolean;
  bed_asset: string | null;
  bed_start_offset_seconds: string;
  bed_lead_seconds: string;
  bed_lead_volume: string;
  bed_under_voice_volume: string;
  bed_fade_out_seconds: string;
  bed_intro_volume: string;
  bed_choices: {id: string; name: string; duration: number; path: string}[];
};
type Row = {name: string; [key: string]: string | number};
type Report = {
  id: string;
  created_at: string;
  status: string;
  provider: string;
  presenter: string;
  voice_provider: string | null;
  voice_id: string;
  voice_characters: number | null;
  voice_credits: number | null;
  voice_credits_source: string | null;
  credits_estimate: {credits: number; characters: number; model: string};
  handover_text: string;
  report_text: string;
  return_text: string;
  target_length_seconds: number | null;
  duration: string | null;
  audio_url: string | null;
  queue_status: {status: string; position: number} | null;
};
type ScriptTest = {
  provider: string;
  ai_error: string | null;
  presenter: string;
  intro: string;
  body: string;
  outro: string;
  word_count: number;
  estimated_seconds: number;
  target_length_seconds: number;
  word_budget: number;
  instructions: string;
  input: string;
  data_errors: string;
  snapshot: string;
  credits_estimate: {credits: number; characters: number; model: string};
};
type Overview = {
  latest: {fresh: boolean; age_seconds: number; error: string; parsed_locations: Row[]; sources: {name: string; ok: boolean; error?: string}[]} | null;
  reports: Report[];
};

const mediaBase = API.replace(/\/api\/?$/, "");
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const clock = (iso: string) => new Date(iso).toLocaleString([], {weekday: "short", hour: "2-digit", minute: "2-digit"});

function BedCard({config, busy, onSave}: {config: TrafficSettings; busy: string | null; onSave: (form: FormData) => void}) {
  const pct = (v: string) => Math.round(Number(v) * 100);
  const field = (name: string, label: string, value: string | number, props: Record<string, string>) =>
    <label className="block text-xs text-slate-400">{label}
      <input className="input mt-2" type="number" name={name} defaultValue={value} required {...props}/></label>;
  return <form action={onSave} className="card lg:col-span-2" key={JSON.stringify([config.bed_enabled, config.bed_asset, config.bed_lead_seconds, config.bed_start_offset_seconds, config.bed_fade_out_seconds, config.bed_lead_volume, config.bed_under_voice_volume, config.bed_intro_volume])}>
    <label className="flex items-center gap-3 text-base font-semibold">
      <input type="checkbox" name="bed_enabled" defaultChecked={config.bed_enabled} className="h-4 w-4 accent-cyan-400"/> Music bed under traffic reports
    </label>
    <p className="mt-2 text-sm text-slate-400">Song A plays out, the bed starts, the report comes in over it after the lead-in, then Song B&apos;s intro starts
      as the bed fades so the report ends exactly when Song B&apos;s vocals start.</p>
    <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      <label className="block text-xs text-slate-400 sm:col-span-2">Bed (files in AzuraCast&apos;s &ldquo;Beds&rdquo; folder)
        <select className="input mt-2" name="bed_asset" defaultValue={config.bed_asset ?? ""}>
          <option value="">— choose —</option>
          {config.bed_choices.map(b => <option key={b.id} value={b.id}>{b.name} ({b.duration.toFixed(0)}s)</option>)}
        </select></label>
      {field("bed_start_offset_seconds", "Bed starts (s after Song A ends; negative = over its end)", config.bed_start_offset_seconds, {step: "0.1", min: "-10", max: "10"})}
      {field("bed_lead_seconds", "Bed alone before the report (s)", config.bed_lead_seconds, {step: "0.1", min: "0", max: "15"})}
      {field("bed_lead_volume", "Bed volume on its own (%)", pct(config.bed_lead_volume), {min: "0", max: "100"})}
      {field("bed_under_voice_volume", "Bed volume under the voice (%)", pct(config.bed_under_voice_volume), {min: "0", max: "100"})}
      {field("bed_fade_out_seconds", "Bed fade-out as Song B starts (s)", config.bed_fade_out_seconds, {step: "0.1", min: "0", max: "10"})}
      {field("bed_intro_volume", "Song B intro volume under the voice (%)", pct(config.bed_intro_volume), {min: "0", max: "100"})}
    </div>
    {!config.bed_choices.length && <p className="mt-3 text-xs text-amber">No beds found. Put the bed in a folder called &ldquo;Beds&rdquo; in AzuraCast&apos;s media; it is picked up within 5 minutes.</p>}
    <p className="mt-3 text-xs text-slate-500">If the intro is longer than the report, Song B starts after the lead-in and the report comes in later, still ending on the vocals. Use &ldquo;Preview mix&rdquo; on a report to hear it exactly as it will air.</p>
    <button className="btn btn-primary mt-4" disabled={!!busy}>{busy === "bed" ? "Saving…" : "Save bed settings"}</button>
  </form>;
}

function ScheduleCard({config, busy, onSave}: {config: TrafficSettings; busy: string | null; onSave: (form: FormData) => void}) {
  const [mode, setMode] = useState(config.schedule_mode);
  const next = config.next_scheduled;
  return <form action={onSave} className="card lg:col-span-2" key={JSON.stringify(config.next_scheduled) + config.schedule_minutes + config.schedule_mode}>
    <div className="flex flex-wrap items-start justify-between gap-3">
      <label className="flex items-center gap-3 text-base font-semibold">
        <input type="checkbox" name="schedule_enabled" defaultChecked={config.schedule_enabled} className="h-4 w-4 accent-cyan-400"/> Scheduled traffic updates
      </label>
      {config.schedule_enabled && next && <span className="pill">Next: {clock(next.scheduled_for)}{next.estimated_air_time ? ` · airs ≈ ${clock(next.estimated_air_time)} before ${next.before_song}` : ""}</span>}
    </div>
    <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      <label className="block text-xs text-slate-400">When
        <select className="input mt-2" name="schedule_mode" value={mode} onChange={e => setMode(e.target.value as "times" | "interval")}>
          <option value="times">At minutes past the hour</option>
          <option value="interval">Every N minutes</option>
        </select>
      </label>
      {mode === "times"
        ? <label className="block text-xs text-slate-400">Minutes past each hour (0 = top of the hour)
            <input className="input mt-2" name="schedule_minutes" defaultValue={config.schedule_minutes} placeholder="0, 30" required/></label>
        : <label className="block text-xs text-slate-400">Every (minutes)
            <input className="input mt-2" type="number" min="10" max="240" name="schedule_interval_minutes" defaultValue={config.schedule_interval_minutes} required/></label>}
      <label className="block text-xs text-slate-400">From
        <input className="input mt-2" type="time" name="schedule_start_time" defaultValue={config.schedule_start_time.slice(0, 5)} required/></label>
      <label className="block text-xs text-slate-400">Until
        <input className="input mt-2" type="time" name="schedule_end_time" defaultValue={config.schedule_end_time.slice(0, 5)} required/></label>
    </div>
    <div className="mt-3 flex flex-wrap gap-3 text-sm text-slate-300">
      {DAYS.map((d, i) => <label key={d} className="flex items-center gap-1.5"><input type="checkbox" name={`day${i}`} defaultChecked={config.schedule_days.includes(String(i))} className="accent-cyan-400"/>{d}</label>)}
    </div>
    <p className="mt-3 text-xs text-slate-500">Times are in the station&apos;s timezone{next ? ` (${next.timezone})` : ""}. A report plays at the song change nearest each time; it is written and voiced about 10 minutes before, so the data is fresh. &ldquo;Until&rdquo; earlier than &ldquo;From&rdquo; runs overnight. A scheduled report replaces an AI DJ link planned for the same song change.</p>
    <button className="btn btn-primary mt-4" disabled={!!busy}>{busy === "schedule" ? "Saving…" : "Save schedule"}</button>
  </form>;
}

function creditsLabel(report: Report) {
  const estimate = report.credits_estimate;
  if (!estimate) return null;
  const est = `≈ ${estimate.credits.toLocaleString()} credits est. (${estimate.characters.toLocaleString()} chars, ${estimate.model})`;
  if (report.voice_provider === "elevenlabs" && report.voice_credits != null && report.voice_credits_source === "header")
    return `${est} · ElevenLabs charged ${report.voice_credits.toLocaleString()}`;
  if (report.voice_provider !== "elevenlabs") return `${est} if voiced with ElevenLabs`;
  return est;
}

function voiceLabel(provider: string | null) {
  if (provider === "elevenlabs") return "ElevenLabs voice";
  if (provider === "mock") return "Placeholder voice (ElevenLabs not configured)";
  return provider || "No audio";
}

function rowDetail(row: Row) {
  return Object.entries(row).filter(([key]) => key !== "name" && key !== "source").map(([key, value]) => `${key}: ${value}`).join(" · ");
}

export default function Traffic() {
  const client = useQueryClient();
  const overview = useQuery({queryKey: ["traffic"], queryFn: () => getJSON<Overview>("/traffic/")});
  const settings = useQuery({queryKey: ["traffic-settings"], queryFn: () => getJSON<TrafficSettings>("/traffic/settings/")});
  const sources = useQuery({queryKey: ["traffic-sources"], queryFn: () => getJSON<Source[]>("/traffic/sources/")});
  const [message, setMessage] = useState<{text: string; error?: boolean} | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [preview, setPreview] = useState<{source: string; rows: Row[]; raw: string} | null>(null);
  const [scriptTest, setScriptTest] = useState<ScriptTest | null>(null);
  const [voiceDraft, setVoiceDraft] = useState<string | null>(null);
  const [voiced, setVoiced] = useState<Report | null>(null);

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
      client.invalidateQueries({queryKey: ["traffic"]});
      client.invalidateQueries({queryKey: ["traffic-sources"]});
      client.invalidateQueries({queryKey: ["queue"]});
      client.invalidateQueries({queryKey: ["elevenlabs-usage"]});
    }
  }

  function formSettings(form: FormData) {
    return {
      prompt: String(form.get("prompt") ?? ""),
      target_length_seconds: Number(form.get("target_length_seconds")),
      intro_text: String(form.get("intro_text") ?? ""),
      outro_text: String(form.get("outro_text") ?? ""),
      reporter_voice_id: String(form.get("reporter_voice_id") ?? "").trim(),
      reporter_name: String(form.get("reporter_name") ?? "").trim(),
    };
  }

  const voiceScript = (test: ScriptTest) => run("voice-script", async () => {
    const result = await sendJSON<{report: Report}>("/traffic/", {action: "generate", script: {
      intro: test.intro, body: test.body, outro: test.outro, snapshot: test.snapshot, provider: test.provider,
    }});
    setVoiced(result.report);
    return `Audio made (${Number(result.report.duration || 0).toFixed(1)}s, ${voiceLabel(result.report.voice_provider)}). Listen below, then add it to the queue.`;
  });

  const testScript = (form: FormData) => void run("test-script", async () => {
    setScriptTest(null);
    setVoiced(null);
    const result = await sendJSON<ScriptTest>("/traffic/", {action: "test_script", settings: formSettings(form)});
    setScriptTest(result);
    return result.provider === "openai" ? "Script written by ChatGPT. Nothing was voiced or queued." : "Script written by the offline writer (see why below). Nothing was voiced or queued.";
  });

  const saveBed = (form: FormData) => void run("bed", async () => {
    const fraction = (name: string) => String(Number(form.get(name)) / 100);
    await sendJSON("/traffic/settings/", {
      bed_enabled: form.get("bed_enabled") === "on",
      bed_asset: String(form.get("bed_asset") || "") || null,
      bed_start_offset_seconds: String(form.get("bed_start_offset_seconds")),
      bed_lead_seconds: String(form.get("bed_lead_seconds")),
      bed_fade_out_seconds: String(form.get("bed_fade_out_seconds")),
      bed_lead_volume: fraction("bed_lead_volume"),
      bed_under_voice_volume: fraction("bed_under_voice_volume"),
      bed_intro_volume: fraction("bed_intro_volume"),
    }, "PATCH");
    client.invalidateQueries({queryKey: ["traffic-settings"]});
    return "Bed settings saved. They apply to the next traffic report the engine mixes.";
  });

  const saveSchedule = (form: FormData) => void run("schedule", async () => {
    const days = DAYS.map((_, i) => form.get(`day${i}`) === "on" ? String(i) : "").join("");
    const scheduleMode = String(form.get("schedule_mode"));
    await sendJSON("/traffic/settings/", {
      schedule_enabled: form.get("schedule_enabled") === "on",
      schedule_mode: scheduleMode,
      // Only the field for the chosen mode is on the form.
      ...(scheduleMode === "times"
        ? {schedule_minutes: String(form.get("schedule_minutes") ?? "")}
        : {schedule_interval_minutes: Number(form.get("schedule_interval_minutes"))}),
      schedule_start_time: String(form.get("schedule_start_time")),
      schedule_end_time: String(form.get("schedule_end_time")),
      schedule_days: days,
    }, "PATCH");
    client.invalidateQueries({queryKey: ["traffic-settings"]});
    return "Traffic schedule saved.";
  });

  const saveSettings = (form: FormData) => void run("settings", async () => {
    await sendJSON("/traffic/settings/", formSettings(form), "PATCH");
    client.invalidateQueries({queryKey: ["traffic-settings"]});
    return "Traffic settings saved.";
  });

  const addSource = (form: FormData) => void run("add-source", async () => {
    await sendJSON("/traffic/sources/", {name: String(form.get("name")), url: String(form.get("url")), enabled: true});
    return "Data source added.";
  });

  const toggleSource = (source: Source) => run(`toggle-${source.id}`, async () => {
    await sendJSON(`/traffic/sources/${source.id}/`, {enabled: !source.enabled}, "PATCH");
    return source.enabled ? `${source.name} disabled.` : `${source.name} enabled.`;
  });

  const removeSource = (source: Source) => run(`remove-${source.id}`, async () => {
    const response = await fetch(`${API}/traffic/sources/${source.id}/`, {method: "DELETE", credentials: "include", headers: authHeaders()});
    if (!response.ok) throw new Error(`Could not remove ${source.name}.`);
    return `${source.name} removed.`;
  });

  const testSource = (source: Source) => run(`test-${source.id}`, async () => {
    const result = await sendJSON<{rows: Row[]; preview: string}>(`/traffic/sources/${source.id}/test/`, {});
    setPreview({source: source.name, rows: result.rows, raw: result.preview});
    return `${source.name} responded with ${result.rows.length} readable entries.`;
  });

  const generate = (queue: boolean) => run(queue ? "queue" : "generate", async () => {
    const result = await sendJSON<{report: Report; queued: {position: number}[]}>("/traffic/", {action: "generate", queue});
    const seconds = Number(result.report.duration || 0).toFixed(1);
    return queue
      ? `Traffic report (${seconds}s) added to the queue at position ${result.queued[0]?.position}. It will be mixed into the next song transition.`
      : `Traffic report generated (${seconds}s). Review it below, then add it to the queue.`;
  });

  const queueReport = (report: Report) => run(`queue-${report.id}`, async () => {
    const result = await sendJSON<{queued: {position: number}[]}>(`/traffic/reports/${report.id}/queue/`, {});
    return `Report added to the queue at position ${result.queued[0]?.position}.`;
  });

  const latest = overview.data?.latest;
  const config = settings.data;

  return <>
    <Header
      eyebrow="Production"
      title="Traffic reports"
      description="AI-written traffic from your own JSON data sources, voiced by a presenter and mixed into the next song transition like a jingle."
      action={<div className="flex gap-2">
        <button className="btn" disabled={!!busy} onClick={() => generate(false)}>{busy === "generate" ? "Generating…" : "Generate preview"}</button>
        <button className="btn btn-primary" disabled={!!busy} onClick={() => generate(true)}>{busy === "queue" ? "Generating…" : "Add traffic to queue"}</button>
      </div>}
    />
    {message && <div className={`mb-4 text-sm ${message.error ? "text-amber" : "text-cyan"}`}>{message.text}</div>}

    <div className="grid gap-4 lg:grid-cols-2">
      <div className="card">
        <div className="label">Data sources</div>
        <p className="mt-2 text-sm text-slate-400">Public JSON APIs. Every enabled source is fetched fresh when a report is written, and the script uses only what they return.</p>
        <div className="mt-4 space-y-3">
          {sources.data?.length === 0 && <p className="text-sm text-amber">No sources yet. Add one below.</p>}
          {sources.data?.map(source => <div key={source.id} className="rounded-lg border border-line p-3">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <div className="font-semibold">{source.name} {!source.enabled && <span className="text-xs text-slate-500">(disabled)</span>}</div>
                <div className="truncate text-xs text-slate-500" title={source.url}>{source.url}</div>
                {source.last_error && <div className="mt-1 text-xs text-amber">{source.last_error}</div>}
              </div>
              <div className="flex shrink-0 gap-2">
                <button className="btn" disabled={!!busy} onClick={() => testSource(source)}>{busy === `test-${source.id}` ? "Testing…" : "Test"}</button>
                <button className="btn" disabled={!!busy} onClick={() => toggleSource(source)}>{source.enabled ? "Disable" : "Enable"}</button>
                <button className="btn" disabled={!!busy} onClick={() => removeSource(source)}>Remove</button>
              </div>
            </div>
          </div>)}
        </div>
        <form action={addSource} className="mt-4 grid gap-2 sm:grid-cols-[1fr_2fr_auto]">
          <input className="input" name="name" placeholder="Name, e.g. ETS2 Sim 1" required/>
          <input className="input" name="url" type="url" placeholder="https://…/top.json" required/>
          <button className="btn btn-primary" disabled={!!busy}>Add</button>
        </form>
        {preview && <div className="mt-4 border-t border-line pt-3">
          <div className="label">Test result: {preview.source}</div>
          <div className="mt-2 space-y-1 text-sm">
            {preview.rows.length ? preview.rows.map((row, i) => <div key={i} className="flex justify-between gap-3"><span>{row.name}</span><span className="text-xs text-slate-500">{rowDetail(row)}</span></div>)
              : <p className="text-xs text-slate-500">No list of named entries found. The AI still receives the raw JSON below.</p>}
          </div>
          <pre className="mt-2 max-h-40 overflow-auto rounded bg-black/30 p-2 text-xs text-slate-400">{preview.raw}</pre>
        </div>}
      </div>

      {config && <form action={saveSettings} className="card" key={JSON.stringify(config)}>
        <div className="label">Report settings</div>
        <label className="mt-4 block text-xs text-slate-400">Prompt: extra instructions for the AI
          <textarea className="input mt-2 min-h-28" name="prompt" defaultValue={config.prompt} placeholder="e.g. Group roads by country, mention the server name, keep it upbeat. Ignore entries with fewer than 5 players."/>
        </label>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          <label className="block text-xs text-slate-400">Target length (seconds)
            <input className="input mt-2" name="target_length_seconds" type="number" min="10" max="180" defaultValue={config.target_length_seconds} required/>
          </label>
          <label className="block text-xs text-slate-400">ElevenLabs voice ID
            <input className="input mt-2 font-mono" name="reporter_voice_id" defaultValue={config.reporter_voice_id}
              placeholder={`${config.main_dj.voice_id} (main DJ)`} spellCheck={false} autoComplete="off"
              onChange={event => setVoiceDraft(event.target.value.trim())}/>
          </label>
        </div>
        {(() => {
          const voice = voiceDraft ?? config.reporter_voice_id;
          const ownReporter = !!voice && voice !== config.main_dj.voice_id;
          return ownReporter
            ? <label className="mt-3 block rounded-lg border border-cyan/40 p-3 text-xs text-slate-300">This isn&apos;t {config.main_dj.name}&apos;s voice. What should the traffic reporter be called?
                <input className="input mt-2" name="reporter_name" defaultValue={config.reporter_name} placeholder="e.g. Alex" required/>
              </label>
            : <p className="mt-2 text-xs text-slate-500">Read by the main DJ, {config.main_dj.name}. Enter a different voice ID to use a separate traffic reporter.</p>;
        })()}
        <label className="mt-3 block text-xs text-slate-400">Intro text (read word for word; {"{station}"} and {"{presenter}"} are filled in)
          <input className="input mt-2" name="intro_text" defaultValue={config.intro_text}/>
        </label>
        <label className="mt-3 block text-xs text-slate-400">Outro text
          <input className="input mt-2" name="outro_text" defaultValue={config.outro_text}/>
        </label>
        <p className="mt-3 text-xs text-slate-500">Reports are mixed like jingles: they start over the outgoing song&apos;s outro with the music ducked, and end on the next song&apos;s vocal cue. A report takes the place of the jingle at that point.</p>
        <div className="mt-4 flex flex-wrap gap-2">
          <button className="btn btn-primary" disabled={!!busy}>Save settings</button>
          <button className="btn" type="submit" formAction={testScript} disabled={!!busy}>{busy === "test-script" ? "Writing…" : "Test script"}</button>
        </div>
        <p className="mt-2 text-xs text-slate-500">Test script fetches fresh data and writes the text with the values above, saved or not. No audio, nothing queued.</p>
      </form>}
    </div>

    {config && <div className="mt-4 grid gap-4 lg:grid-cols-2"><ScheduleCard config={config} busy={busy} onSave={saveSchedule}/><BedCard config={config} busy={busy} onSave={saveBed}/></div>}

    {scriptTest && <div className="card mt-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="label">Script test</div>
          <div className="mt-2 text-sm text-slate-400">
            {scriptTest.provider === "openai" ? "Written by ChatGPT" : "Written by the offline writer"} · {scriptTest.presenter} · {scriptTest.word_count} words · about {scriptTest.estimated_seconds}s (target {scriptTest.target_length_seconds}s) · ≈ {scriptTest.credits_estimate.credits.toLocaleString()} ElevenLabs credits to voice
          </div>
        </div>
        <button className="btn" onClick={() => setScriptTest(null)}>Close</button>
      </div>
      {scriptTest.ai_error && <p className="mt-3 text-sm text-amber">ChatGPT was not used: {scriptTest.ai_error}</p>}
      {scriptTest.data_errors && <p className="mt-2 text-xs text-amber">Some sources failed: {scriptTest.data_errors}</p>}
      <p className="mt-4 text-lg leading-relaxed"><span className="text-slate-400">{scriptTest.intro}</span> {scriptTest.body} <span className="text-slate-400">{scriptTest.outro}</span></p>
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <button className="btn btn-primary" disabled={!!busy} onClick={() => voiceScript(scriptTest)}>{busy === "voice-script" ? "Making audio…" : "Make audio from this script"}</button>
        <span className="text-xs text-slate-500">Voices this exact text with the saved voice settings. Nothing is queued.</span>
      </div>
      {voiced && <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
        {voiced.audio_url && <audio controls autoPlay src={`${mediaBase}${voiced.audio_url}`}/>}
        <span className="text-xs text-slate-500">{voiced.presenter} · {voiceLabel(voiced.voice_provider)} · {Number(voiced.duration || 0).toFixed(1)}s{creditsLabel(voiced) ? ` · ${creditsLabel(voiced)}` : ""}</span>
        {voiced.status === "ready" && <button className="btn" disabled={!!busy} onClick={() => queueReport(voiced).then(ok => { if (ok) setVoiced({...voiced, status: "queued"}); })}>Add to queue</button>}
        {voiced.status === "queued" && <span className="pill">queued</span>}
        {voiced.audio_url && <MixPreview kind="traffic" id={voiced.id}/>}
      </div>}
      <details className="mt-4">
        <summary className="cursor-pointer text-xs text-slate-400">What was sent to ChatGPT</summary>
        <div className="mt-2 text-xs text-slate-500">Instructions</div>
        <pre className="mt-1 whitespace-pre-wrap rounded bg-black/30 p-2 text-xs text-slate-300">{scriptTest.instructions}</pre>
        <div className="mt-2 text-xs text-slate-500">Data ({scriptTest.input.length.toLocaleString()} characters)</div>
        <pre className="mt-1 max-h-60 overflow-auto whitespace-pre-wrap rounded bg-black/30 p-2 text-xs text-slate-400">{scriptTest.input}</pre>
      </details>
    </div>}

    <div className="mt-4 grid gap-4 lg:grid-cols-3">
      <div className="card">
        <div className="label">Latest data</div>
        <div className={`mt-3 text-xl font-semibold ${latest?.fresh ? "text-cyan" : "text-amber"}`}>{latest ? (latest.fresh ? "Fresh" : "Unavailable") : "Not fetched yet"}</div>
        <p className="mt-2 text-xs text-slate-500">{latest ? `${latest.age_seconds}s old` : "Use Test on a source, or generate a report."}</p>
        {latest?.error && <p className="mt-2 text-xs text-amber">{latest.error}</p>}
      </div>
      <div className="card lg:col-span-2">
        <div className="label">Entries in the latest data</div>
        <div className="mt-3 grid gap-2 sm:grid-cols-2">
          {latest?.parsed_locations?.length ? latest.parsed_locations.slice(0, 10).map((row, i) => <div key={i} className="rounded-lg border border-line p-3">
            <div className="flex justify-between gap-2"><span>{row.name}</span>{row.players !== undefined && <b>{row.players}</b>}</div>
            <div className="text-xs text-slate-500">{rowDetail(row)}</div>
          </div>) : <span className="text-sm text-slate-500">No entries yet.</span>}
        </div>
      </div>
    </div>

    <div className="card mt-4">
      <div className="label">Reports</div>
      {!overview.data?.reports?.length && <p className="mt-3 text-sm text-slate-500">No reports yet.</p>}
      {overview.data?.reports?.map(report => <div key={report.id} className="mt-3 border-t border-line pt-3">
        <p><span className="text-slate-400">{report.handover_text}</span> {report.report_text} <span className="text-slate-400">{report.return_text}</span></p>
        <div className="mt-2 flex flex-wrap items-center gap-3 text-xs text-slate-500">
          <span>{new Date(report.created_at).toLocaleTimeString()}</span>
          <span>{report.presenter}</span>
          <span>{voiceLabel(report.voice_provider)}</span>
          {creditsLabel(report) && <span>{creditsLabel(report)}</span>}
          <span>{report.provider === "openai" ? "Written by OpenAI" : report.provider === "offline" ? "Written offline (no AI configured)" : report.provider}</span>
          {report.duration && <span>{Number(report.duration).toFixed(1)}s{report.target_length_seconds ? ` (target ${report.target_length_seconds}s)` : ""}</span>}
          {report.queue_status ? <span className="pill">{report.queue_status.status} · #{report.queue_status.position}</span> : <span className="pill">{report.status}</span>}
          {report.audio_url && <audio controls preload="none" className="h-8" src={`${mediaBase}${report.audio_url}`}/>}
          {report.status === "ready" && <button className="btn" disabled={!!busy} onClick={() => queueReport(report)}>{busy === `queue-${report.id}` ? "Adding…" : "Add to queue"}</button>}
        </div>
        {report.audio_url && <div className="mt-2"><MixPreview kind="traffic" id={report.id}/></div>}
      </div>)}
    </div>
  </>;
}
