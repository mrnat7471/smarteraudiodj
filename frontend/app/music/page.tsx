"use client";

import {useCallback, useEffect, useMemo, useRef, useState} from "react";
import {useQuery, useQueryClient} from "@tanstack/react-query";
import {Folder, Pause, Play, RefreshCw, Upload, X} from "lucide-react";
import {Header} from "@/components/header";
import {API, authHeaders, getJSON, sendJSON, withToken} from "@/lib/api";

type CuePoints = {cue_in: string; vocal_start: string; outro_start: string; cue_out: string; has_vocals: boolean; manually_verified: boolean};
type Track = {
  id: string; artist: string; title: string; duration: string; enabled: boolean; play_count: number; last_played: string | null;
  file_url: string; cue_points?: CuePoints; azuracast_path: string; azuracast_playlists: string[];
};
type Jingle = {id: string; name: string; duration: string; enabled: boolean; azuracast_path: string; audio_url: string};
type Summary = {songs: number; enabled: number; verified: number; needs_cues: number; instrumental: number; jingles: number; jingles_enabled: number; azuracast: boolean};
type Filter = "all" | "needs" | "verified" | "instrumental" | "disabled";
type Marker = "cue_in" | "vocal_start" | "outro_start" | "cue_out";

const MEDIA = API.replace(/\/api\/?$/, "");
const MARKERS: {key: Marker; label: string; short: string; color: string; hotkey: string}[] = [
  {key: "cue_in", label: "Cue in", short: "IN", color: "#9aa7b8", hotkey: "i"},
  {key: "vocal_start", label: "Vocals start", short: "VOX", color: "#4de4d2", hotkey: "v"},
  {key: "outro_start", label: "Outro starts", short: "OUT", color: "#ffb84d", hotkey: "o"},
  {key: "cue_out", label: "Cue out", short: "END", color: "#9aa7b8", hotkey: "e"},
];

const fmt = (s: number) => {
  if (!Number.isFinite(s)) return "0:00";
  const m = Math.floor(s / 60);
  return `${m}:${(s % 60).toFixed(1).padStart(4, "0")}`;
};
const fmtLong = (s: number) => `${Math.floor(s / 60)}:${(s % 60).toFixed(3).padStart(6, "0")}`;
const folderOf = (path: string) => path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";

function cueStatus(track: Track) {
  const c = track.cue_points;
  if (!c) return {label: "No cues", tone: "amber"};
  if (!c.has_vocals) return {label: "Instrumental", tone: "slate"};
  if (c.manually_verified) return {label: "Verified", tone: "cyan"};
  return {label: "Needs cues", tone: "amber"};
}

function CueBar({track}: {track: Track}) {
  const c = track.cue_points, d = Number(track.duration) || 1;
  if (!c) return null;
  const pct = (v: string) => `${Math.max(0, Math.min(100, (Number(v) / d) * 100))}%`;
  return <div className="cue-bar" title={`In ${fmt(+c.cue_in)} · Vocals ${fmt(+c.vocal_start)} · Outro ${fmt(+c.outro_start)} · Out ${fmt(+c.cue_out)}`}>
    <span className="cue-bar-play" style={{left: pct(c.cue_in), width: `calc(${pct(c.cue_out)} - ${pct(c.cue_in)})`}}/>
    {c.has_vocals && <span className="cue-bar-intro" style={{left: pct(c.cue_in), width: `calc(${pct(c.vocal_start)} - ${pct(c.cue_in)})`}}/>}
    <span className="cue-bar-outro" style={{left: pct(c.outro_start), width: `calc(${pct(c.cue_out)} - ${pct(c.outro_start)})`}}/>
  </div>;
}

function Switch({on, onChange, label}: {on: boolean; onChange: () => void; label: string}) {
  return <button type="button" role="switch" aria-checked={on} aria-label={label} className={`switch ${on ? "on" : ""}`} onClick={onChange}><span/></button>;
}

/* ------------------------------------------------------------------ */
/* Waveform cue editor                                                 */
/* ------------------------------------------------------------------ */

function CueEditor({track, onClose, onSaved}: {track: Track; onClose: () => void; onSaved: (message: string) => void}) {
  const duration = Number(track.duration);
  const start = track.cue_points;
  const [cues, setCues] = useState<Record<Marker, number>>({
    cue_in: Number(start?.cue_in ?? 0), vocal_start: Number(start?.vocal_start ?? 0),
    outro_start: Number(start?.outro_start ?? duration), cue_out: Number(start?.cue_out ?? duration),
  });
  const [hasVocals, setHasVocals] = useState(start?.has_vocals ?? true);
  const [view, setView] = useState<[number, number]>([0, duration]);
  const [samples, setSamples] = useState<Float32Array | null>(null);
  const [sampleRate, setSampleRate] = useState(44100);
  const [loadError, setLoadError] = useState("");
  const [playing, setPlaying] = useState(false);
  const [playhead, setPlayhead] = useState(0);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const canvas = useRef<HTMLCanvasElement>(null);
  const audio = useRef<HTMLAudioElement>(null);
  const drag = useRef<Marker | null>(null);
  const stopAt = useRef<number | null>(null);

  // Decode once in the browser to draw an accurate waveform.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const response = await fetch(`${MEDIA}${new URL(track.file_url, MEDIA).pathname}`, {credentials: "include", headers: authHeaders()});
        if (!response.ok) throw new Error(`Audio could not be loaded (${response.status}).`);
        const context = new AudioContext();
        const buffer = await context.decodeAudioData(await response.arrayBuffer());
        const mono = new Float32Array(buffer.length);
        for (let ch = 0; ch < buffer.numberOfChannels; ch++) {
          const data = buffer.getChannelData(ch);
          for (let i = 0; i < data.length; i++) mono[i] += data[i] / buffer.numberOfChannels;
        }
        context.close();
        if (!cancelled) { setSamples(mono); setSampleRate(buffer.sampleRate); }
      } catch (e) {
        if (!cancelled) setLoadError(e instanceof Error ? e.message : "Audio could not be decoded.");
      }
    })();
    return () => { cancelled = true; };
  }, [track.file_url]);

  const draw = useCallback(() => {
    const el = canvas.current;
    if (!el) return;
    const dpr = window.devicePixelRatio || 1;
    const width = el.clientWidth, height = el.clientHeight;
    el.width = width * dpr; el.height = height * dpr;
    const g = el.getContext("2d")!;
    g.scale(dpr, dpr);
    g.clearRect(0, 0, width, height);
    const [v0, v1] = view;
    const x = (t: number) => ((t - v0) / (v1 - v0)) * width;
    // Regions
    g.fillStyle = "rgba(0,0,0,.45)";
    g.fillRect(0, 0, Math.max(0, x(cues.cue_in)), height);
    g.fillRect(x(cues.cue_out), 0, width, height);
    if (hasVocals) { g.fillStyle = "rgba(77,228,210,.09)"; g.fillRect(x(cues.cue_in), 0, x(cues.vocal_start) - x(cues.cue_in), height); }
    g.fillStyle = "rgba(255,184,77,.1)"; g.fillRect(x(cues.outro_start), 0, x(cues.cue_out) - x(cues.outro_start), height);
    // Waveform (min/max per pixel)
    if (samples) {
      const mid = height / 2;
      g.fillStyle = "#5d7591";
      const perPx = ((v1 - v0) * sampleRate) / width;
      for (let px = 0; px < width; px++) {
        const a = Math.floor((v0 * sampleRate) + px * perPx), b = Math.min(samples.length, Math.floor(a + Math.max(1, perPx)));
        let lo = 0, hi = 0;
        for (let i = Math.max(0, a); i < b; i += Math.max(1, Math.floor((b - a) / 64))) { const s = samples[i]; if (s < lo) lo = s; if (s > hi) hi = s; }
        g.fillRect(px, mid - hi * mid * 0.95, 1, Math.max(1, (hi - lo) * mid * 0.95));
      }
    }
    // Markers
    for (const m of MARKERS) {
      if (m.key === "vocal_start" && !hasVocals) continue;
      const mx = x(cues[m.key]);
      if (mx < -2 || mx > width + 2) continue;
      g.fillStyle = m.color; g.fillRect(mx - 1, 0, 2, height);
      g.font = "600 10px Inter, system-ui"; const w = g.measureText(m.short).width + 8;
      const lx = Math.min(Math.max(0, mx - w / 2), width - w);
      g.fillRect(lx, 0, w, 15); g.fillStyle = "#07110f"; g.fillText(m.short, lx + 4, 11);
    }
    // Playhead
    const px = x(playhead);
    if (px >= 0 && px <= width) { g.fillStyle = "#ffffff"; g.fillRect(px, 0, 1, height); }
  }, [cues, hasVocals, playhead, samples, sampleRate, view]);

  useEffect(() => { draw(); }, [draw]);
  useEffect(() => { const r = () => draw(); window.addEventListener("resize", r); return () => window.removeEventListener("resize", r); }, [draw]);

  // Smooth playhead while playing; stop at audition end points.
  useEffect(() => {
    if (!playing) return;
    let frame = 0;
    const tick = () => {
      const t = audio.current?.currentTime ?? 0;
      setPlayhead(t);
      if (stopAt.current !== null && t >= stopAt.current) { audio.current?.pause(); stopAt.current = null; }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing]);

  const timeAt = (clientX: number) => {
    const rect = canvas.current!.getBoundingClientRect();
    return Math.min(duration, Math.max(0, view[0] + ((clientX - rect.left) / rect.width) * (view[1] - view[0])));
  };
  const setMarker = (key: Marker, value: number) => {
    setCues(c => ({...c, [key]: Math.round(Math.min(duration, Math.max(0, value)) * 1000) / 1000}));
    setError("");
  };
  const seek = (t: number, until: number | null = null) => {
    if (!audio.current) return;
    audio.current.currentTime = Math.max(0, Math.min(duration, t));
    setPlayhead(audio.current.currentTime);
    stopAt.current = until;
  };
  const play = (from?: number, until: number | null = null) => {
    if (from !== undefined) seek(from, until);
    audio.current?.play();
  };
  const toggle = () => (audio.current?.paused ? play() : audio.current?.pause());

  const onPointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const rect = canvas.current!.getBoundingClientRect();
    const near = MARKERS.filter(m => m.key !== "vocal_start" || hasVocals)
      .map(m => ({m, dx: Math.abs(((cues[m.key] - view[0]) / (view[1] - view[0])) * rect.width - (e.clientX - rect.left))}))
      .sort((a, b) => a.dx - b.dx)[0];
    if (near && near.dx < 9) { drag.current = near.m.key; canvas.current!.setPointerCapture(e.pointerId); }
    else seek(timeAt(e.clientX));
  };
  const onPointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => { if (drag.current) setMarker(drag.current, timeAt(e.clientX)); };
  const onPointerUp = () => { drag.current = null; };

  const zoom = (factor: number) => {
    const centre = playhead || (view[0] + view[1]) / 2;
    const span = Math.min(duration, Math.max(2, (view[1] - view[0]) * factor));
    const a = Math.max(0, Math.min(duration - span, centre - span / 2));
    setView([a, a + span]);
  };

  // Keyboard: space play/pause, I/V/O/E set markers at the playhead.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.tagName === "INPUT") return;
      if (e.key === " ") { e.preventDefault(); toggle(); return; }
      const m = MARKERS.find(x => x.hotkey === e.key.toLowerCase());
      if (m && (m.key !== "vocal_start" || hasVocals)) setMarker(m.key, audio.current?.currentTime ?? playhead);
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const problems = () => {
    const {cue_in, vocal_start, outro_start, cue_out} = cues;
    if (cue_out <= cue_in) return "Cue out must be after cue in.";
    if (hasVocals && (vocal_start < cue_in || vocal_start > cue_out)) return "Vocals must start between cue in and cue out.";
    if (outro_start < cue_in || outro_start > cue_out) return "The outro must start between cue in and cue out.";
    return "";
  };

  async function save() {
    const p = problems();
    if (p) { setError(p); return; }
    setSaving(true);
    try {
      await sendJSON(`/music/tracks/${track.id}/cue-points/`, {
        cue_in: cues.cue_in.toFixed(3), vocal_start: (hasVocals ? cues.vocal_start : cues.cue_in).toFixed(3),
        outro_start: cues.outro_start.toFixed(3), cue_out: cues.cue_out.toFixed(3), has_vocals: hasVocals,
      }, "PATCH");
      onSaved(`Cue points saved for ${track.title}${track.azuracast_path ? " (also in AzuraCast)" : ""}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Cue points could not be saved.");
    } finally {
      setSaving(false);
    }
  }

  const intro = Math.max(0, cues.vocal_start - cues.cue_in), outro = Math.max(0, cues.cue_out - cues.outro_start);
  return <div className="drawer-backdrop" onClick={onClose}>
    <aside className="drawer" onClick={e => e.stopPropagation()}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="label">Cue points</div>
          <div className="mt-1 truncate text-lg font-semibold">{track.title}</div>
          <div className="truncate text-sm text-slate-400">{track.artist}</div>
        </div>
        <button className="icon-btn" onClick={onClose} aria-label="Close"><X size={18}/></button>
      </div>

      <div className="waveform mt-4">
        {!samples && !loadError && <div className="waveform-msg">Loading waveform…</div>}
        {loadError && <div className="waveform-msg text-amber">{loadError}</div>}
        <canvas ref={canvas} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerLeave={onPointerUp}/>
      </div>
      <audio ref={audio} src={withToken(track.file_url)} preload="auto" onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onEnded={() => setPlaying(false)}/>

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button className="btn btn-primary" onClick={toggle}>{playing ? <Pause size={15}/> : <Play size={15}/>}</button>
        <span className="font-mono text-sm text-slate-300">{fmtLong(playhead)}</span>
        <span className="mx-1 text-slate-600">|</span>
        <button className="btn" onClick={() => setView([0, duration])}>Full</button>
        <button className="btn" onClick={() => setView([Math.max(0, cues.cue_in - 2), Math.min(duration, Math.max(cues.vocal_start + 8, cues.cue_in + 30))])}>Intro</button>
        <button className="btn" onClick={() => setView([Math.max(0, Math.min(cues.outro_start - 8, cues.cue_out - 30)), Math.min(duration, cues.cue_out + 2)])}>Outro</button>
        <button className="btn" onClick={() => zoom(0.5)}>Zoom in</button>
        <button className="btn" onClick={() => zoom(2)}>Zoom out</button>
      </div>
      <div className="mt-2 flex flex-wrap gap-2">
        {hasVocals && <button className="btn" onClick={() => play(Math.max(0, cues.vocal_start - 3), cues.vocal_start + 2)}>Audition vocals (−3 s)</button>}
        <button className="btn" onClick={() => play(Math.max(0, cues.outro_start - 2), cues.cue_out)}>Audition outro</button>
        <button className="btn" onClick={() => play(cues.cue_in)}>Play from cue in</button>
      </div>

      <div className="mt-5 grid gap-2 sm:grid-cols-2">
        {MARKERS.map(m => {
          const off = m.key === "vocal_start" && !hasVocals;
          return <div key={m.key} className={`marker-field ${off ? "opacity-40" : ""}`} style={{borderLeftColor: m.color}}>
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-slate-300">{m.label}</span>
              <kbd>{m.hotkey.toUpperCase()}</kbd>
            </div>
            <div className="mt-2 flex gap-2">
              <input className="input font-mono" type="number" step="0.001" min="0" max={duration} disabled={off}
                value={cues[m.key]} onChange={e => setMarker(m.key, Number(e.target.value))}/>
              <button className="btn whitespace-nowrap" disabled={off} onClick={() => setMarker(m.key, audio.current?.currentTime ?? playhead)}>Set here</button>
            </div>
          </div>;
        })}
      </div>

      <label className="mt-4 flex items-center gap-3 text-sm text-slate-300">
        <Switch on={hasVocals} onChange={() => setHasVocals(v => !v)} label="Has vocals"/>
        {hasVocals ? "Has vocals" : "Instrumental: jingles end at the station's standard intro point"}
      </label>

      <div className="mt-4 rounded-lg border border-line p-3 text-xs text-slate-400">
        Intro before vocals <b className="text-cyan">{intro.toFixed(1)} s</b> · outro <b className="text-amber">{outro.toFixed(1)} s</b>. Jingles play over these, ending exactly on the vocals.
        <div className="mt-1 text-slate-500">Drag markers, click to seek. Keys: Space play/pause, I V O E set markers, Esc close.</div>
      </div>

      {error && <p className="mt-3 text-sm text-amber">{error}</p>}
      <div className="mt-4 flex gap-2">
        <button className="btn btn-primary" disabled={saving} onClick={save}>{saving ? "Saving…" : "Save cue points"}</button>
        <button className="btn" onClick={onClose}>Cancel</button>
      </div>
    </aside>
  </div>;
}

/* ------------------------------------------------------------------ */
/* Page                                                                */
/* ------------------------------------------------------------------ */

export default function MusicLibrary() {
  const client = useQueryClient();
  const tracks = useQuery({queryKey: ["tracks"], queryFn: () => getJSON<Track[]>("/music/tracks/")});
  const jingles = useQuery({queryKey: ["jingles"], queryFn: () => getJSON<Jingle[]>("/library/jingles/")});
  const summary = useQuery({queryKey: ["library-summary"], queryFn: () => getJSON<Summary>("/music/tracks/summary/")});
  const [tab, setTab] = useState<"songs" | "jingles">("songs");
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [folder, setFolder] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [editing, setEditing] = useState<Track | null>(null);
  const [preview, setPreview] = useState<{url: string; label: string} | null>(null);
  const [message, setMessage] = useState<{text: string; error?: boolean} | null>(null);
  const [busy, setBusy] = useState("");
  const upload = useRef<HTMLInputElement>(null);

  const refresh = () => ["tracks", "jingles", "library-summary"].forEach(k => client.invalidateQueries({queryKey: [k]}));
  async function run(label: string, work: () => Promise<string>) {
    setBusy(label); setMessage(null);
    try { setMessage({text: await work()}); } catch (e) { setMessage({text: e instanceof Error ? e.message : String(e), error: true}); }
    finally { setBusy(""); refresh(); }
  }

  const all = tracks.data ?? [];
  const folders = useMemo(() => [...new Set(all.map(t => folderOf(t.azuracast_path || "")).filter(Boolean))].sort(), [all]);
  const rows = all.filter(t => {
    const f = folderOf(t.azuracast_path || "");
    if (folder && f !== folder && !f.startsWith(`${folder}/`)) return false;
    const q = search.trim().toLowerCase();
    if (q && !`${t.artist} ${t.title} ${t.azuracast_path}`.toLowerCase().includes(q)) return false;
    const status = cueStatus(t).label;
    if (filter === "needs") return status === "Needs cues" || status === "No cues";
    if (filter === "verified") return status === "Verified";
    if (filter === "instrumental") return status === "Instrumental";
    if (filter === "disabled") return !t.enabled;
    return true;
  });
  const allSelected = rows.length > 0 && rows.every(t => selected.has(t.id));
  const toggleRow = (id: string) => setSelected(s => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const bulk = (action: string, label: string) => run(action, async () => {
    const result = await sendJSON<{updated: number}>("/music/tracks/bulk/", {ids: [...selected], action});
    setSelected(new Set());
    return `${label}: ${result.updated} song${result.updated === 1 ? "" : "s"}.`;
  });
  const s = summary.data;

  return <>
    <Header eyebrow="Library" title="Music library"
      description={s ? `${s.songs} songs (${s.verified} with verified cues, ${s.needs_cues} need cues) · ${s.jingles} jingles${s.azuracast ? " · synced with AzuraCast" : ""}` : "Songs and jingles from AzuraCast, with cue points for smooth transitions."}
      action={<div className="flex gap-2">
        {s?.azuracast && <button className="btn" disabled={!!busy} onClick={() => run("sync", async () => {
          const r = await sendJSON<{created: string[]; updated: string[]; disabled: string[]}>("/music/tracks/azuracast-sync/", {});
          return `Synced with AzuraCast: ${r.created.length} new, ${r.updated.length} updated, ${r.disabled.length} removed.`;
        })}><RefreshCw size={14} className={`mr-1 inline ${busy === "sync" ? "animate-spin" : ""}`}/>Sync</button>}
        <button className="btn btn-primary" disabled={!!busy} onClick={() => upload.current?.click()}><Upload size={14} className="mr-1 inline"/>{busy === "upload" ? "Uploading…" : "Upload"}</button>
        <input ref={upload} type="file" accept="audio/mpeg,.mp3" multiple hidden onChange={e => {
          const files = [...(e.target.files ?? [])]; e.target.value = "";
          if (!files.length) return;
          run("upload", async () => {
            const body = new FormData(); files.forEach(f => body.append("files", f));
            const r = await fetch(`${API}/music/tracks/upload/`, {method: "POST", body, credentials: "include", headers: authHeaders()});
            const data = await r.json().catch(() => ({}));
            if (!r.ok && !data.tracks?.length) throw new Error(data.errors?.[0]?.error || data.detail || "Upload failed.");
            return `Uploaded ${data.tracks.length} song${data.tracks.length === 1 ? "" : "s"}${s?.azuracast ? " to AzuraCast" : ""}${data.errors?.length ? `, ${data.errors.length} failed` : ""}. Set their cue points next.`;
          });
        }}/>
      </div>}
    />
    {message && <div className={`mb-3 text-sm ${message.error ? "text-amber" : "text-cyan"}`}>{message.text}</div>}

    <div className="mb-3 flex gap-1 border-b border-line">
      {(["songs", "jingles"] as const).map(t => <button key={t} className={`tab ${tab === t ? "active" : ""}`} onClick={() => setTab(t)}>
        {t === "songs" ? `Songs${s ? ` (${s.songs})` : ""}` : `Jingles${s ? ` (${s.jingles})` : ""}`}
      </button>)}
    </div>

    {tab === "songs" ? <div className="card p-0">
      <div className="flex flex-wrap items-center gap-2 border-b border-line p-3">
        <input className="input max-w-xs" placeholder="Search title, artist or file" value={search} onChange={e => setSearch(e.target.value)}/>
        <div className="flex flex-wrap gap-1">
          {([["all", "All"], ["needs", "Needs cues"], ["verified", "Verified"], ["instrumental", "Instrumental"], ["disabled", "Disabled"]] as [Filter, string][]).map(([k, label]) =>
            <button key={k} className={`chip ${filter === k ? "active" : ""}`} onClick={() => setFilter(k)}>{label}</button>)}
        </div>
        {selected.size > 0 && <div className="ml-auto flex flex-wrap items-center gap-2 text-sm">
          <span className="text-slate-400">{selected.size} selected</span>
          <button className="btn" onClick={() => bulk("enable", "Enabled")}>Enable</button>
          <button className="btn" onClick={() => bulk("disable", "Disabled")}>Disable</button>
          <button className="btn" onClick={() => bulk("instrumental", "Marked instrumental")}>Instrumental</button>
          <button className="btn" onClick={() => bulk("vocals", "Marked as having vocals")}>Has vocals</button>
        </div>}
      </div>

      {folders.length > 1 && <div className="flex flex-wrap items-center gap-1 px-3 pt-3 text-sm text-slate-400">
        <Folder size={14} className="mr-1 text-amber"/>
        <button className={`chip ${folder === "" ? "active" : ""}`} onClick={() => setFolder("")}>All folders</button>
        {folders.map(f => <button key={f} className={`chip ${folder === f ? "active" : ""}`} onClick={() => setFolder(f)}>{f}</button>)}
      </div>}

      <div className="overflow-x-auto">
        <table className="library-table">
          <thead><tr>
            <th className="w-8"><input type="checkbox" checked={allSelected} onChange={() => setSelected(allSelected ? new Set() : new Set(rows.map(t => t.id)))}/></th>
            <th className="w-10"/>
            <th className="w-28"/>
            <th>Title</th><th>Length</th><th>Cue points</th><th>Playlists</th><th>Plays</th><th>On</th>
          </tr></thead>
          <tbody>
            {rows.map(t => {
              const st = cueStatus(t);
              return <tr key={t.id} className={t.enabled ? "" : "opacity-50"}>
                <td><input type="checkbox" checked={selected.has(t.id)} onChange={() => toggleRow(t.id)}/></td>
                <td><button className="icon-btn" aria-label={`Preview ${t.title}`} onClick={() => setPreview({url: t.file_url, label: `${t.artist} – ${t.title}`})}><Play size={14}/></button></td>
                <td><button className={`btn whitespace-nowrap ${st.label === "Verified" ? "" : "btn-primary"}`} onClick={() => setEditing(t)}>
                  {st.label === "Verified" ? "Edit cues" : "Set cues"}</button></td>
                <td className="min-w-64">
                  <button className="text-left font-semibold hover:text-cyan" onClick={() => setEditing(t)}>{t.title}</button>
                  <div className="text-xs text-slate-400">{t.artist}</div>
                  {t.azuracast_path && <div className="mt-0.5 truncate text-[11px] text-slate-600">{t.azuracast_path}</div>}
                </td>
                <td className="font-mono text-xs">{fmt(Number(t.duration))}</td>
                <td className="min-w-48">
                  <button className={`status status-${st.tone}`} onClick={() => setEditing(t)}>{st.label}</button>
                  <CueBar track={t}/>
                </td>
                <td>{t.azuracast_playlists?.length ? t.azuracast_playlists.map(p => <span key={p} className="pill mb-1 mr-1">{p}</span>) : <span className="text-xs text-slate-600">—</span>}</td>
                <td className="text-xs text-slate-400">{t.play_count}{t.last_played ? <div className="text-slate-600">{new Date(t.last_played).toLocaleDateString()}</div> : null}</td>
                <td><Switch on={t.enabled} label={`${t.title} enabled`} onChange={() => run(`toggle-${t.id}`, async () => {
                  await sendJSON(`/music/tracks/${t.id}/`, {enabled: !t.enabled}, "PATCH");
                  return `${t.title} ${t.enabled ? "disabled" : "enabled"}.`;
                })}/></td>
              </tr>;
            })}
            {!rows.length && <tr><td colSpan={9} className="p-8 text-center text-slate-500">{tracks.isLoading ? "Loading…" : "No songs match."}</td></tr>}
          </tbody>
        </table>
      </div>
    </div> : <div className="card p-0">
      <p className="border-b border-line p-3 text-sm text-slate-400">Jingles come from AzuraCast&apos;s <b>Jingles</b> playlist. Switch one off to stop SMARTERaudiodj using it.</p>
      <table className="library-table">
        <thead><tr><th className="w-10"/><th>Jingle</th><th>Length</th><th>File</th><th>On</th></tr></thead>
        <tbody>
          {jingles.data?.map(j => <tr key={j.id} className={j.enabled ? "" : "opacity-50"}>
            <td><button className="icon-btn" aria-label={`Preview ${j.name}`} onClick={() => setPreview({url: `${MEDIA}${j.audio_url}`, label: j.name})}><Play size={14}/></button></td>
            <td className="font-semibold">{j.name}</td>
            <td className="font-mono text-xs">{fmt(Number(j.duration))}</td>
            <td className="text-xs text-slate-500">{j.azuracast_path || "local file"}</td>
            <td><Switch on={j.enabled} label={`${j.name} enabled`} onChange={() => run(`jingle-${j.id}`, async () => {
              await sendJSON(`/library/jingles/${j.id}/`, {enabled: !j.enabled}, "PATCH");
              return `${j.name} ${j.enabled ? "disabled" : "enabled"}.`;
            })}/></td>
          </tr>)}
        </tbody>
      </table>
    </div>}

    {preview && <div className="preview-bar">
      <div className="min-w-0 truncate text-sm"><span className="label mr-2">Preview</span>{preview.label}</div>
      <audio key={preview.url} src={withToken(preview.url)} controls autoPlay/>
      <button className="icon-btn" onClick={() => setPreview(null)} aria-label="Close preview"><X size={16}/></button>
    </div>}

    {editing && <CueEditor track={editing} onClose={() => setEditing(null)} onSaved={text => { setEditing(null); setMessage({text}); refresh(); }}/>}
  </>;
}
