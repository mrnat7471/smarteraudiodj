"use client";

import {useState} from "react";
import {useQuery, useQueryClient} from "@tanstack/react-query";
import {Header} from "@/components/header";
import {getJSON, sendJSON} from "@/lib/api";

type Provider = {id: string; kind: string; model: string; configured: boolean; last_error: string; settings?: Record<string, string | null>};
type Mixing = Record<MixingKey, string>;
type MixingKey =
  | "jingle_volume" | "song_a_normal_volume" | "song_a_under_jingle_volume"
  | "song_b_under_jingle_volume" | "song_b_normal_volume" | "song_a_duck_fade_seconds"
  | "song_b_rise_seconds" | "jingle_fade_in_seconds" | "jingle_fade_out_seconds"
  | "instrumental_intro_seconds" | "transition_max_window_seconds";

const MIXING_FIELDS: {key: MixingKey; label: string; step: string; hint: string}[] = [
  {key: "jingle_volume", label: "Jingle level", step: "0.05", hint: "gain"},
  {key: "song_a_normal_volume", label: "Outgoing song level", step: "0.05", hint: "gain"},
  {key: "song_a_under_jingle_volume", label: "Outgoing song under jingle", step: "0.05", hint: "gain"},
  {key: "song_b_under_jingle_volume", label: "Next song under jingle", step: "0.05", hint: "gain"},
  {key: "song_b_normal_volume", label: "Next song level", step: "0.05", hint: "gain"},
  {key: "song_a_duck_fade_seconds", label: "Duck fade", step: "0.05", hint: "seconds"},
  {key: "song_b_rise_seconds", label: "Rise to vocal", step: "0.05", hint: "seconds"},
  {key: "jingle_fade_in_seconds", label: "Jingle fade in", step: "0.01", hint: "seconds"},
  {key: "jingle_fade_out_seconds", label: "Jingle fade out", step: "0.01", hint: "seconds"},
  {key: "instrumental_intro_seconds", label: "Instrumental intro", step: "0.5", hint: "seconds"},
  {key: "transition_max_window_seconds", label: "Max transition window", step: "1", hint: "seconds"},
];

type MainDJ = {presenter: string; name: string; voice_id: string; choices: {id: string; name: string; role: string; voice_id: string}[]};

type StationSettings = {
  mixing: Mixing;
  announce_jingles: boolean;
  announce_traffic: boolean;
  announce_shoutouts: boolean;
  jingle_interval_songs: number;
  enabled_jingle_count: number;
  target_queue_minutes: number;
  song_repeat_hours: number;
  artist_repeat_minutes: number;
  music_folder: string;
  jingles_folder: string;
  beds_folder: string;
  adverts_folder: string;
  nonrotation_jingles_folder: string;
};
type FolderKey = "music_folder" | "jingles_folder" | "beds_folder" | "adverts_folder" | "nonrotation_jingles_folder";
const FOLDERS: [FolderKey, string, string][] = [
  ["music_folder", "Music", "The music library and AutoDJ rotation. Blank = everything not in the folders below."],
  ["jingles_folder", "Jingles", "Rotated between songs; also selectable for ad breaks."],
  ["nonrotation_jingles_folder", "Non-rotation jingles", "Never rotated between songs; for ad break opening/closing jingles."],
  ["beds_folder", "Beds", "Music beds under traffic reports."],
  ["adverts_folder", "Adverts", "Every file plays in each ad break."],
];

function LibraryFolders({settings, onSaved}: {settings: StationSettings; onSaved: (text: string) => void}) {
  const folders = useQuery({queryKey: ["library-folders"], queryFn: () => getJSON<{folders: {path: string; files: number}[]; detail?: string}>("/library/folders/")});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function save(form: FormData) {
    setBusy(true); setError("");
    try {
      const data = Object.fromEntries(FOLDERS.map(([key]) => [key, String(form.get(key) ?? "")]));
      const saved = await sendJSON<StationSettings & {sync_error?: string}>("/station/settings/", data, "PATCH");
      onSaved(saved.sync_error ? `Folders saved, but the library could not be re-synced: ${saved.sync_error}` : "Library folders saved and the library re-synced from AzuraCast.");
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }
  const list = folders.data?.folders ?? [];
  return <form action={save} className="card lg:col-span-2" key={FOLDERS.map(([k]) => settings[k]).join("|")}>
    <div className="label">AzuraCast library folders</div>
    <div className="mt-2 text-xl font-semibold">Which folder holds what</div>
    <p className="mt-2 text-sm text-slate-400">Files are sorted by their folder in AzuraCast&apos;s media (sub-folders included). Only the music folder becomes the music library; changes re-sync the library straight away.</p>
    <div className="mt-4 grid gap-4 sm:grid-cols-2">
      {FOLDERS.map(([key, label, help]) => {
        const current = settings[key];
        const known = list.some(f => f.path === current);
        return <label key={key} className="block text-xs text-slate-400">{label} folder
          <select className="input mt-2" name={key} defaultValue={current}>
            {key === "music_folder" && <option value="">Everything else</option>}
            {current && !known && <option value={current}>{current} (not found in AzuraCast)</option>}
            {list.map(f => <option key={f.path} value={f.path}>{f.path} ({f.files} file{f.files === 1 ? "" : "s"})</option>)}
          </select>
          <span className="mt-1 block text-slate-500">{help}</span>
        </label>;
      })}
    </div>
    {folders.data?.detail && <p className="mt-3 text-xs text-amber">{folders.data.detail}</p>}
    {error && <p className="mt-3 text-sm text-amber">{error}</p>}
    <button className="btn btn-primary mt-4" disabled={busy}>{busy ? "Saving and re-syncing…" : "Save folders"}</button>
  </form>;
}

export default function Settings() {
  const providers = useQuery({queryKey: ["providers"], queryFn: () => getJSON<Provider[]>("/ai/providers/")});
  const station = useQuery({queryKey: ["station-settings"], queryFn: () => getJSON<StationSettings>("/station/settings/")});
  const client = useQueryClient();
  const [message, setMessage] = useState("");
  const [jingleInterval, setJingleInterval] = useState<number | null>(null);
  const mainDj = useQuery({queryKey: ["main-dj"], queryFn: () => getJSON<MainDJ>("/station/main-dj/")});
  const [djChoice, setDjChoice] = useState<string | null>(null);

  async function saveMainDj(form: FormData) {
    try {
      const saved = await sendJSON<MainDJ>("/station/main-dj/", {
        presenter: String(form.get("presenter")),
        name: String(form.get("name")).trim(),
        voice_id: String(form.get("voice_id")).trim(),
      }, "PATCH");
      setDjChoice(null);
      setMessage(`${saved.name} is the main station DJ (voice ${saved.voice_id}).`);
      await Promise.all([
        client.invalidateQueries({queryKey: ["main-dj"]}),
        client.invalidateQueries({queryKey: ["traffic-settings"]}),
        client.invalidateQueries({queryKey: ["presenters"]}),
      ]);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Main DJ could not be saved.");
    }
  }

  async function saveMixing(form: FormData) {
    const mixing = Object.fromEntries(MIXING_FIELDS.map(field => [field.key, String(form.get(field.key))]));
    try {
      await sendJSON("/station/settings/", {mixing}, "PATCH");
      setMessage("Jingle transition mixing saved. Upcoming transitions use the new levels.");
      await Promise.all([
        client.invalidateQueries({queryKey: ["station-settings"]}),
        client.invalidateQueries({queryKey: ["queue"]}),
      ]);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Mixing settings could not be saved.");
    }
  }


  async function saveJingles(form: FormData) {
    try {
      const interval = Number(form.get("jingle_interval_songs"));
      await sendJSON("/station/settings/", {jingle_interval_songs: interval}, "PATCH");
      setJingleInterval(interval);
      setMessage(interval === 0 ? "Automatic jingles are off." : `Jingle rotation saved: one after every ${interval} song${interval === 1 ? "" : "s"}.`);
      await Promise.all([
        client.invalidateQueries({queryKey: ["station-settings"]}),
        client.invalidateQueries({queryKey: ["queue"]}),
      ]);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Jingle settings could not be saved.");
    }
  }

  async function saveProvider(form: FormData) {
    const id = String(form.get("id"));
    const key = String(form.get("api_key"));
    const body: {enabled: boolean; model: string; api_key?: string; settings?: Record<string, string>} = {enabled: true, model: String(form.get("model"))};
    if (key) body.api_key = key;
    if (form.has("balance_usd")) {
      // Credit left counts down from the moment a new balance is saved.
      body.settings = {
        balance_usd: String(form.get("balance_usd") ?? "").trim(),
        input_per_million: String(form.get("input_per_million") ?? "").trim(),
        output_per_million: String(form.get("output_per_million") ?? "").trim(),
      };
    }
    try {
      await sendJSON(`/ai/providers/${id}/`, body, "PATCH");
      setMessage("Provider saved securely.");
      client.invalidateQueries({queryKey: ["providers"]});
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Provider could not be saved.");
    }
  }

  async function testProvider(id: string) {
    try {
      await sendJSON(`/ai/providers/${id}/test/`, {});
      setMessage("Credentials verified by the provider.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Provider test failed.");
    }
  }

  return <>
    <Header eyebrow="Configuration" title="Station settings" description="Main DJ, jingle rotation and mixing, and your OpenAI and ElevenLabs keys. Station, mounts and live DJs are managed in AzuraCast."/>
    {message && <div className="mb-4 text-sm text-cyan">{message}</div>}
    <div className="grid gap-4 lg:grid-cols-2">

      {mainDj.data && (() => {
        const selected = mainDj.data.choices.find(p => p.id === (djChoice ?? mainDj.data.presenter)) ?? mainDj.data.choices[0];
        return <form action={saveMainDj} className="card" key={`${mainDj.data.presenter}-${selected?.id}-${mainDj.data.voice_id}`}>
          <div className="label">Main station DJ</div>
          <div className="mt-2 text-xl font-semibold">{mainDj.data.name}</div>
          <p className="mt-2 text-sm text-slate-400">The default voice for presenter links and traffic reports, voiced with ElevenLabs.</p>
          <label className="mt-4 block text-xs text-slate-400">Presenter
            <select className="input mt-2" name="presenter" value={selected?.id} onChange={event => setDjChoice(event.target.value)}>
              {mainDj.data.choices.map(p => <option key={p.id} value={p.id}>{p.name} ({p.role})</option>)}
            </select>
          </label>
          <label className="mt-3 block text-xs text-slate-400">On-air name
            <input className="input mt-2" name="name" defaultValue={selected?.name} required/>
          </label>
          <label className="mt-3 block text-xs text-slate-400">ElevenLabs voice ID
            <input className="input mt-2 font-mono" name="voice_id" defaultValue={selected?.voice_id} spellCheck={false} autoComplete="off" required/>
          </label>
          <button className="btn btn-primary mt-4">Save main DJ</button>
        </form>;
      })()}

      {station.data && <LibraryFolders settings={station.data} onSaved={text => {
        setMessage(text);
        ["station-settings", "library-folders", "tracks", "adverts", "traffic-settings"].forEach(k => client.invalidateQueries({queryKey: [k]}));
      }}/>}

      {station.data && <div className="card">
        <div className="label">Now playing in AzuraCast</div>
        <div className="mt-2 text-xl font-semibold">Send metadata for…</div>
        <p className="mt-2 text-sm text-slate-400">When on, AzuraCast shows the item while it plays (e.g. &ldquo;Traffic update&rdquo;), then the next song when its vocals start. When off, AzuraCast goes straight from song to song.</p>
        <div className="mt-4 space-y-3">
          {([["announce_jingles", "Jingles"], ["announce_traffic", "Traffic reports"], ["announce_shoutouts", "Shoutouts"]] as const).map(([key, label]) =>
            <label key={key} className="flex items-center justify-between gap-3 text-sm text-slate-300">
              {label}
              <input type="checkbox" className="h-4 w-4 accent-cyan-400" checked={station.data[key]} onChange={async event => {
                try {
                  await sendJSON("/station/settings/", {[key]: event.target.checked}, "PATCH");
                  setMessage(`${label}: metadata ${event.target.checked ? "sent" : "not sent"} to AzuraCast from the next transition.`);
                  client.invalidateQueries({queryKey: ["station-settings"]});
                } catch (error) {
                  setMessage(error instanceof Error ? error.message : "Setting could not be saved.");
                }
              }}/>
            </label>)}
        </div>
        <p className="mt-4 text-xs text-slate-500">AzuraCast&apos;s &ldquo;Playing Next&rdquo; always shows the song SMARTERaudiodj will really play next.</p>
      </div>}

      <form action={saveJingles} className="card">
        <div className="flex items-start justify-between gap-3">
          <div>
            <div className="label">Jingle rotation</div>
            <div className="mt-2 text-xl font-semibold">Sweepers between songs</div>
          </div>
          <span className="pill"><span className={station.data?.enabled_jingle_count ? "dot" : ""}/>{station.data?.enabled_jingle_count ?? 0} available</span>
        </div>
        <p className="mt-3 text-sm text-slate-400">Choose how often AutoDJ inserts one of your enabled jingle assets. Existing committed audio is left untouched.</p>
        <label className="mt-4 block text-xs text-slate-400">Play a jingle
          <select className="input mt-2" name="jingle_interval_songs" value={jingleInterval ?? station.data?.jingle_interval_songs ?? 0} onChange={event => setJingleInterval(Number(event.target.value))}>
            <option value="0">Off</option>
            <option value="1">Between every song</option>
            <option value="2">After every 2 songs</option>
            <option value="3">After every 3 songs</option>
            <option value="4">After every 4 songs</option>
            <option value="5">After every 5 songs</option>
          </select>
        </label>
        <button className="btn btn-primary mt-4" disabled={station.isLoading || !station.data?.enabled_jingle_count}>Save jingle rotation</button>
        {!station.isLoading && !station.data?.enabled_jingle_count && <p className="mt-3 text-xs text-amber">Add at least one enabled jingle asset before turning rotation on.</p>}
      </form>

      {station.data && <form action={saveMixing} className="card lg:col-span-2" key={JSON.stringify(station.data.mixing)}>
        <div className="label">Jingle transitions</div>
        <div className="mt-2 text-xl font-semibold">Cue-aware mixing</div>
        <p className="mt-3 text-sm text-slate-400">Jingles play in full over the outgoing song&apos;s outro and end exactly on the next song&apos;s vocal cue. Levels are linear amplitude gains (1.0 = unchanged), not loudness targets.</p>
        <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {MIXING_FIELDS.map(field => <label className="block text-xs text-slate-400" key={field.key}>{field.label} <span className="text-slate-500">({field.hint})</span>
            <input className="input mt-2" name={field.key} type="number" min="0" step={field.step} defaultValue={station.data.mixing[field.key]} required/>
          </label>)}
        </div>
        <button className="btn btn-primary mt-4">Save mixing</button>
      </form>}



      {providers.data?.map(provider => <form action={saveProvider} className="card" key={provider.id}>
        <input type="hidden" name="id" value={provider.id}/>
        <div className="flex justify-between"><div className="value capitalize">{provider.kind}</div><span className="pill"><span className={provider.configured ? "dot" : ""}/>{provider.configured ? "Configured" : "Mock mode"}</span></div>
        <label className="mt-4 block text-xs text-slate-400">Model<input className="input mt-2" name="model" defaultValue={provider.model}/></label>
        <label className="mt-4 block text-xs text-slate-400">New API key<input className="input mt-2" name="api_key" type="password" autoComplete="new-password" spellCheck={false} placeholder="Paste key (never shown again)"/></label>
        {provider.kind === "openai" && <>
          <label className="mt-4 block text-xs text-slate-400">Credit balance (USD), from your OpenAI billing page
            <input className="input mt-2" name="balance_usd" type="number" min="0" step="0.01" defaultValue={provider.settings?.balance_usd ?? ""} placeholder="e.g. 10.00"/>
          </label>
          <p className="mt-1 text-xs text-slate-500">The Overview counts down from this as scripts are written. Update it after a top-up.</p>
          <div className="mt-3 grid grid-cols-2 gap-2">
            <label className="block text-xs text-slate-400">Price / 1M input tokens (optional)<input className="input mt-2" name="input_per_million" type="number" min="0" step="0.01" defaultValue={provider.settings?.input_per_million ?? ""} placeholder="0.40"/></label>
            <label className="block text-xs text-slate-400">Price / 1M output tokens (optional)<input className="input mt-2" name="output_per_million" type="number" min="0" step="0.01" defaultValue={provider.settings?.output_per_million ?? ""} placeholder="1.60"/></label>
          </div>
        </>}
        {provider.last_error && <p className="mt-3 text-xs text-amber">{provider.last_error}</p>}
        <div className="mt-4 flex gap-2"><button className="btn btn-primary">Save securely</button><button className="btn" type="button" onClick={() => testProvider(provider.id)}>Test credentials</button></div>
      </form>)}
    </div>
  </>;
}
