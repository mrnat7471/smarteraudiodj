"use client";

import {useEffect, useState} from "react";
import {useMutation, useQuery, useQueryClient} from "@tanstack/react-query";
import {Header} from "@/components/header";
import {getJSON, sendJSON} from "@/lib/api";

type Item = {
  id: string;
  position: number;
  status: string;
  item_type: string;
  manual: boolean;
  estimated_duration: string;
  playback_started_at?: string | null;
  playout_payload?: {
    artist?: string;
    title?: string;
    source_duration?: string;
    transition?: {
      case?: string;
      timeline?: Record<string, string>;
      fallbacks?: string[];
      warnings?: string[];
    };
  };
  overlay_timing?: OverlayTiming | null;
  estimated_start?: string | null;
  track_detail?: {
    artist: string;
    title: string;
    duration: string;
    cue_points?: {
      cue_in: string;
      vocal_start: string;
      outro_start: string;
      cue_out: string;
    };
  };
};

type OverlayTiming = {
  starts_at: string; ends_at: string; next_song_at: string; before_previous_end: number; gap: number;
  duration: number; previous: string; next: string; previous_playing: boolean;
};

const clock = (iso: string) => new Date(iso).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"});

function OverlayStart({timing, now}: {timing: OverlayTiming; now: number}) {
  const inSeconds = (new Date(timing.starts_at).getTime() - now) / 1000;
  const lead = timing.before_previous_end;
  const where = lead > 0.05 ? `${lead.toFixed(1)}s before ${timing.previous} ends`
    : lead < -0.05 ? `${(-lead).toFixed(1)}s into ${timing.next}'s intro` : `as ${timing.previous} ends`;
  return <div className="min-w-52" title={`Ends ${clock(timing.ends_at)} on the vocal cue of ${timing.next}. Estimate: exact timing is set when the engine reserves the songs.`}>
    <div className="font-mono font-semibold text-cyan">Starts ~{clock(timing.starts_at)}</div>
    <div className="text-xs text-slate-400">{inSeconds > 0 ? `in ${formatRemaining(inSeconds)}` : "due now"} · {timing.duration.toFixed(1)}s long</div>
    <div className="mt-1 max-w-60 truncate text-xs text-slate-500">{where}</div>
    <div className="max-w-60 truncate text-xs text-slate-500">{timing.gap > 0 ? `${timing.gap.toFixed(1)}s speech-only gap, then ` : "Ends on the vocal of "}{timing.next}</div>
  </div>;
}

function StartTime({item, now}: {item: Item; now: number}) {
  if (!item.estimated_start) return <span className="text-slate-600">—</span>;
  const delta = (new Date(item.estimated_start).getTime() - now) / 1000;
  return <div className="whitespace-nowrap">
    <div className={`font-mono ${item.status === "playing" ? "text-slate-400" : "font-semibold text-white"}`}>{item.status === "playing" ? "" : "~"}{clock(item.estimated_start)}</div>
    <div className="text-xs text-slate-500">{item.status === "playing" ? "on air" : delta > 0 ? `in ${formatRemaining(delta)}` : "due now"}</div>
  </div>;
}

// "presenter" items are AI DJ links, or shoutouts (titled "Shoutout: …").
function typeLabel(item: Item) {
  if (item.item_type !== "presenter") return item.item_type;
  return item.playout_payload?.title?.startsWith("Shoutout:") ? "Shoutout" : "AI DJ";
}

type TransitionEstimate = {
  total: number;
  outro: number;
  intro: number;
  nextTitle: string;
};

function useNow() {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

function formatRemaining(seconds: number) {
  const safe = Math.max(0, Math.ceil(seconds));
  return `${Math.floor(safe / 60)}:${String(safe % 60).padStart(2, "0")}`;
}

function remainingFor(item: Item, now: number) {
  if (item.status !== "playing" || !item.playback_started_at) return null;
  // A jingle's estimated_duration only counts the gap it adds between songs.
  const duration = Number(item.playout_payload?.source_duration || item.estimated_duration || item.track_detail?.duration || 0);
  const elapsed = (now - new Date(item.playback_started_at).getTime()) / 1000;
  return Math.max(0, duration - elapsed);
}

function transitionAfter(items: Item[], index: number): TransitionEstimate | null {
  const currentCues = items[index].track_detail?.cue_points;
  if (!currentCues) return null;
  const nextTrack = items.slice(index + 1).find(item => item.track_detail?.cue_points);
  const nextCues = nextTrack?.track_detail?.cue_points;
  if (!nextTrack?.track_detail || !nextCues) return null;

  const outro = Math.max(0, Number(currentCues.cue_out) - Number(currentCues.outro_start));
  const intro = Math.max(0, Number(nextCues.vocal_start) - Number(nextCues.cue_in));
  return {total: outro + intro, outro, intro, nextTitle: nextTrack.track_detail.title};
}

function formatTransition(seconds: number) {
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes}:${String(Math.round(seconds % 60)).padStart(2, "0")}`;
}

export default function Queue() {
  const client = useQueryClient();
  const now = useNow();
  const [message, setMessage] = useState("");
  const queue = useQuery({
    queryKey: ["queue"],
    queryFn: () => getJSON<Item[]>("/station/queue/"),
    refetchInterval: 5000,
  });
  const replenish = useMutation({
    mutationFn: () => sendJSON<{created: number}>("/station/queue/replenish/", {}),
    onSuccess: data => {
      setMessage(`Queue replenished${data.created ? ` with ${data.created} new item${data.created === 1 ? "" : "s"}` : ""}.`);
      client.invalidateQueries({queryKey: ["queue"]});
    },
  });
  const skip = useMutation({
    mutationFn: () => sendJSON("/station/queue/skip/", {}),
    onSuccess: () => {
      setMessage("Skip accepted by the playout engine.");
      window.setTimeout(() => client.invalidateQueries({queryKey: ["queue"]}), 800);
    },
  });
  const restart = useMutation({
    mutationFn: () => sendJSON<{detail: string}>("/station/engine/restart/", {}),
    onSuccess: data => {
      setMessage(data.detail);
      client.invalidateQueries({queryKey: ["queue"]});
      window.setTimeout(() => client.invalidateQueries({queryKey: ["queue"]}), 8000);
    },
  });
  const error = replenish.error || skip.error || restart.error;

  return <>
    <Header
      eyebrow="Automation"
      title="Live queue"
      description="Planned, prepared and committed playout. Engine acknowledgement controls the live state."
      action={<div className="flex gap-2">
        <button className="btn" disabled={replenish.isPending} onClick={() => {setMessage(""); replenish.mutate();}}>{replenish.isPending ? "Replenishing…" : "Replenish"}</button>
        <button className="btn btn-primary" disabled={skip.isPending} onClick={() => {setMessage(""); skip.mutate();}}>{skip.isPending ? "Skipping…" : "Skip current"}</button>
        <button className="btn" disabled={restart.isPending} title="Clear the queue, build a fresh one and restart Liquidsoap" onClick={() => {
          if (!window.confirm("Restart the engine?\n\nThe queue is cleared and rebuilt, and Liquidsoap restarts: the stream drops for a few seconds while AzuraCast covers the gap. Queued shoutouts and traffic reports keep their audio and can be added again.")) return;
          setMessage(""); restart.mutate();
        }}>{restart.isPending ? "Restarting…" : "Restart engine"}</button>
      </div>}
    />
    {message && <div className="mb-4 text-sm text-cyan">{message}</div>}
    {error && <div className="mb-4 text-sm text-amber">{error instanceof Error ? error.message : String(error)}</div>}
    <div className="card overflow-x-auto">
      <table>
        <thead><tr><th>#</th><th>Type</th><th>Item</th><th>Status</th><th>Est. start</th><th>Time left</th><th>Est. transition</th><th>Source</th></tr></thead>
        <tbody>{queue.data?.map((item, index) => {
          const remaining = remainingFor(item, now);
          const transition = transitionAfter(queue.data, index);
          const overlay = item.item_type === "jingle" ? item.playout_payload?.transition : undefined;
          const title = item.track_detail?.title || item.playout_payload?.title || item.item_type;
          const artist = item.track_detail?.artist || item.playout_payload?.artist;
          return <tr key={item.id}>
            <td>{item.position}</td>
            <td className="capitalize">{typeLabel(item)}</td>
            <td><b>{title}</b><div className="text-xs text-slate-500">{artist}</div></td>
            <td><span className="pill"><span className={item.status === "playing" ? "dot" : ""}/>{item.status}</span></td>
            <td><StartTime item={item} now={now}/></td>
            <td>{remaining === null ? "—" : remaining <= 0 ? <span className="text-xs text-amber">Awaiting playout sync</span> : <span className="font-mono font-semibold text-cyan">{formatRemaining(remaining)} left</span>}</td>
            <td>{item.overlay_timing && item.item_type !== "jingle" ? <OverlayStart timing={item.overlay_timing} now={now}/> : overlay?.timeline ? <div className="min-w-44" title={[...(overlay.fallbacks || []), ...(overlay.warnings || [])].join("\n")}>
              <div className="font-mono font-semibold text-cyan">{Number(overlay.timeline.jingle_start).toFixed(1)}s → {Number(overlay.timeline.jingle_end).toFixed(1)}s</div>
              <div className="text-xs text-slate-500">Over outro; next song at {Number(overlay.timeline.song_b_start).toFixed(1)}s</div>
              {item.overlay_timing && <div className="text-xs text-slate-300">Starts ~{clock(item.overlay_timing.starts_at)}</div>}
              <div className="text-xs text-slate-400">{Number(overlay.timeline.gap_between_songs) > 0 ? `${Number(overlay.timeline.gap_between_songs).toFixed(1)}s jingle-only gap` : "No gap · ends on vocal cue"}{overlay.fallbacks?.length ? " · cue fallback" : ""}</div>
            </div> : transition ? <div className="min-w-44">
              <div className="font-mono font-semibold text-cyan">{formatTransition(transition.total)}</div>
              <div className="text-xs text-slate-500">{formatTransition(transition.outro)} outro + {formatTransition(transition.intro)} intro</div>
              <div className="mt-1 max-w-52 truncate text-xs text-slate-400" title={transition.nextTitle}>to {transition.nextTitle}</div>
            </div> : "—"}</td>
            <td>{item.manual ? "Manual" : "AutoDJ"}</td>
          </tr>;
        })}</tbody>
      </table>
    </div>
  </>;
}
