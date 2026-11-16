"use client";

import {useRef, useState} from "react";
import {API, sendJSON} from "@/lib/api";

type Preview = {
  url: string; where: string; song_a: string; song_b: string; bed: boolean;
  markers: {at: number; label: string}[]; warnings: string[]; fallbacks: string[];
};

const MEDIA = API.replace(/\/api\/?$/, "");

/** "Preview mix": renders Song A -> this clip -> Song B through the live
 * engine's own transition code and plays it. */
export function MixPreview({kind, id}: {kind: "link" | "shoutout" | "traffic"; id: string}) {
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const audio = useRef<HTMLAudioElement>(null);

  async function make() {
    setBusy(true); setError("");
    try {
      setPreview(await sendJSON<Preview>("/preview/", {kind, id}));
      window.setTimeout(() => audio.current?.play().catch(() => undefined), 50);
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }
  const seek = (t: number) => {
    if (!audio.current) return;
    audio.current.currentTime = Math.max(0, t - 2);
    audio.current.play().catch(() => undefined);
  };

  return <div className="w-full">
    <button type="button" className="btn" disabled={busy} onClick={make}>{busy ? "Rendering mix…" : preview ? "Render again" : "Preview mix"}</button>
    {error && <p className="mt-2 text-xs text-amber">{error}</p>}
    {preview && <div className="mt-3 rounded-lg border border-line p-3">
      <div className="text-xs text-slate-400">{preview.song_a} → {kind === "traffic" ? "traffic" : kind === "shoutout" ? "shoutout" : "AI DJ"}{preview.bed ? " (with bed)" : ""} → {preview.song_b}
        <span className="text-slate-500"> · {preview.where}</span></div>
      <audio ref={audio} controls preload="auto" className="mt-2 w-full" src={`${MEDIA}${preview.url}`}/>
      <div className="mt-2 flex flex-wrap gap-1.5">
        {preview.markers.map(m => <button key={m.label + m.at} type="button" className="pill hover:text-cyan" title="Play from 2 s before"
          onClick={() => seek(m.at)}>{m.at.toFixed(1)}s · {m.label}</button>)}
      </div>
      {[...preview.warnings, ...preview.fallbacks].length > 0 && <p className="mt-2 text-xs text-amber">{[...preview.warnings, ...preview.fallbacks].join(" · ")}</p>}
      <p className="mt-1 text-xs text-slate-500">Rendered by Liquidsoap with the live transition code and loudness, from shortly before the change into Song B&apos;s vocals.</p>
    </div>}
  </div>;
}
