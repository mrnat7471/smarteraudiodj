# SMARTERaudiodj cue-aware transitions (Liquidsoap 2.3).
#
# The backend (backend/playout/transitions.py) calculates every position and
# gain before playback. This file only executes that plan.
#
# How the plan maps onto `cross`:
#   * Song A carries `liq_cross_duration` = W, the transition window. Song B
#     carries `liq_cross_start_duration` = W. `cross` therefore hands the
#     transition the final W seconds of Song A (a.source) and the first W
#     seconds of Song B (b.source).
#   * The transition mixes three independently enveloped sources:
#       Song A tail     starts at 0
#       jingle          starts at sad_jingle_at
#       Song B head     starts at sad_song_b_at
#     Positions come from silence of exact length placed in front of each
#     source, in the stream's own sample clock. They do not depend on
#     wall-clock timers, network latency or decoder speed.
#   * The jingle is not a separate track in the request queue. It is an
#     overlay that is resolved ahead of time and decoded synchronously inside
#     the transition, so it starts on the exact planned frame.
#
# Liquidsoap 2.3 behaviour this relies on (verified by
# liquidsoap/tests/render_transitions.py):
#   * the transition window is min(end buffer of A, start buffer of B);
#   * inside `add`, b.source plays at least that window without stalling;
#   * after the transition source ends, the remainder of Song B continues
#     seamlessly.

# ---------------------------------------------------------------------------
# Overlay requests resolved ahead of time, keyed by the carrier queue item.
# ---------------------------------------------------------------------------
sad_overlay_requests = ref([])

def sad_prefetch_overlay(key, uri) =
  if key != "" and uri != "" then
    thread.run(fast=false, fun () -> begin
      r = request.create(uri)
      if request.resolve(r) then
        sad_overlay_requests := [(key, r), ...sad_overlay_requests()]
      else
        log.severe(label="transition", "Could not prefetch overlay #{uri}.")
        request.destroy(r)
      end
    end)
  end
end

def sad_take_overlay(key, uri) =
  cached = list.assoc.mem(key, sad_overlay_requests())
  if cached then
    r = list.assoc(key, sad_overlay_requests())
    sad_overlay_requests := list.assoc.remove(key, sad_overlay_requests())
    r
  else
    # Not prefetched in time: resolve synchronously. Resolving a local file
    # only takes milliseconds.
    log.important(label="transition", "Overlay #{uri} was not prefetched; resolving now.")
    r = request.create(uri)
    if request.resolve(r) then r else
      request.destroy(r)
      null()
    end
  end
end

# A music bed: a local file resolved on the spot (milliseconds).
def sad_resolve(uri) =
  r = request.create(uri)
  if request.resolve(r) then r else
    log.severe(label="transition", "Could not resolve bed #{uri}.")
    request.destroy(r)
    null()
  end
end

# A source that plays one already-resolved request, synchronously.
def sad_play_once(r) =
  served = ref(false)
  def next() =
    if served() then null() else
      served := true
      r
    end
  end
  request.dynamic(synchronous=true, next)
end

# ---------------------------------------------------------------------------
# Envelopes: "seconds:gain;seconds:gain" with linear interpolation, measured
# from the first sample the source produces.
# ---------------------------------------------------------------------------
def sad_parse_envelope(spec) =
  parts = list.filter(fun (p) -> p != "", string.split(separator=";", spec))
  list.map(fun (p) -> begin
    tg = string.split(separator=":", p)
    (float_of_string(default=0., list.nth(default="0", tg, 0)),
     float_of_string(default=1., list.nth(default="1", tg, 1)))
  end, parts)
end

def sad_gain_at(points, t) =
  if list.is_empty(points) then 1. else
    first = list.hd(default=(0., 1.), points)
    if t <= fst(first) then snd(first) else
      def rec walk(prev, rest) =
        if list.is_empty(rest) then snd(prev) else
          nxt = list.hd(default=prev, rest)
          if t <= fst(nxt) then
            span = fst(nxt) - fst(prev)
            if span <= 0. then snd(nxt) else
              snd(prev) + (snd(nxt) - snd(prev)) * (t - fst(prev)) / span
            end
          else
            walk(nxt, list.tl(rest))
          end
        end
      end
      walk(first, list.tl(points))
    end
  end
end

def sad_envelope(spec, s) =
  points = sad_parse_envelope(spec)
  # Time is the amount of audio this source has produced. That is
  # independent of how far ahead `cross` buffered it on its own clock.
  s = amplify(override=null(), 1., s)
  def gain() =
    sad_gain_at(points, s.elapsed())
  end
  amplify(override=null(), gain, s)
end

def sad_delay(d, s) =
  # amplify(1.) gives plain transition sources the methods `sequence` needs.
  s = amplify(override=null(), 1., s)
  if d > 0. then sequence([blank(duration=d), s]) else sequence([s]) end
end

def sad_float(m, key, default) =
  float_of_string(default=default, list.assoc(default="", key, m))
end

# ---------------------------------------------------------------------------
# Transitions
# ---------------------------------------------------------------------------

# A silent source that carries metadata at given times ([(seconds, meta)],
# ascending). Placed first in an `add`, it decides which metadata the mix
# relays, so the listener display can follow overlays.
def sad_metadata_marker(marks) =
  def rec build(t, rest) =
    if list.is_empty(rest) then [] else
      mark = list.hd(default=(0., []), rest)
      tail = list.tl(rest)
      # The last mark lasts one frame: an input still active after Song B's
      # buffered head ends would make Song B stall for a moment.
      next_t = if list.is_empty(tail) then fst(mark) + 0.02 else fst(list.hd(default=(0., []), tail)) end
      meta = snd(mark)
      [
        # once(): a `sequence` replays its last source while it is available,
        # and blank() is always available, which would never end the mix.
        amplify(override=null(), 1., once(blank(duration=max(0., fst(mark) - t)))),
        amplify(override=null(), 1., once(metadata.map(insert_missing=true, update=false, fun (_) -> meta,
                                                       blank(duration=max(0.02, next_t - fst(mark)))))),
        ...build(max(next_t, fst(mark) + 0.02), tail)
      ]
    end
  end
  sequence(build(0., marks))
end

# Plain music-to-music crossfade, anchored to Song A's outro cue even when
# the buffered window is longer than the outro.
def sad_music_crossfade(a, b) =
  window = sad_float(a.metadata, "liq_cross_duration", 0.)
  outro = sad_float(a.metadata, "sad_outro", window)
  measured = source.duration(a.source)
  lead = max(0., measured - min(outro, window))
  # The incoming item comes first: `add` relays metadata only from its
  # first source, so its title is announced when it becomes audible.
  if outro <= 0. then
    # No outro: Song B follows Song A's last sample.
    add(normalize=false, [sad_delay(measured, b.source), sad_envelope("0:1", a.source)])
  else
    add(normalize=false, [
      sad_delay(lead, sad_envelope("0:0;0.5:1", b.source)),
      sad_envelope("#{lead}:1;#{lead + 1.}:0", a.source)
    ])
  end
end

# Song A -> overlay (jingle) -> Song B, from the plan attached to Song B.
def sad_overlay_transition(~on_overlay_event, a, b) =
  m = b.metadata
  key = list.assoc(default="", "queue_item", m)
  uri = list.assoc(default="", "sad_overlay_uri", m)
  overlay_item = list.assoc(default="", "sad_overlay_item", m)
  window = sad_float(m, "sad_window", 0.)
  # Re-anchor the plan to the measured buffer so Song A's real end stays
  # the reference point if `cross` rounded the window to a frame boundary.
  measured = source.duration(a.source)
  shift = measured - window
  def at(name) = max(0., sad_float(m, name, 0.) + shift) end
  jingle_at = at("sad_jingle_at")
  song_b_at = max(at("sad_song_b_at"), measured)
  vocal_at = at("sad_vocal_at")
  # Optional music bed under the overlay (traffic): from sad_bed_at for
  # sad_bed_duration seconds, then it ends so Song B never stalls on it.
  bed_uri = list.assoc(default="", "sad_bed_uri", m)
  bed_at = at("sad_bed_at")
  bed_len = sad_float(m, "sad_bed_duration", 0.)
  bed_r = if bed_uri != "" and bed_len > 0. then sad_resolve(bed_uri) else null() end
  starts_at = if null.defined(bed_r) then min(bed_at, jingle_at) else jingle_at end

  expected_from = list.assoc(default="", "sad_transition_from", m)
  actual_from = list.assoc(default="", "queue_item", a.metadata)
  if expected_from != "" and expected_from != actual_from then
    log.important(label="transition", "Planned after #{expected_from} but follows #{actual_from}; plan re-anchored to the actual end.")
  end

  r = sad_take_overlay(key, uri)
  if null.defined(r) then
    log.important(label="transition",
      "Overlay plan: window=#{measured}s jingle@#{jingle_at}s songB@#{song_b_at}s vocal@#{vocal_at}s" ^
      (if null.defined(bed_r) then " bed@#{bed_at}s for #{bed_len}s" else "" end))
    jingle = sad_play_once(null.get(r))
    on_overlay_event(overlay_item, "overlay_started", starts_at)
    on_overlay_event(overlay_item, "overlay_finished", vocal_at)
    mix = [
      sad_delay(song_b_at, sad_envelope(list.assoc(default="0:1", "sad_env_b", m), b.source)),
      sad_envelope(list.assoc(default="0:1", "sad_env_a", m), a.source),
      sad_delay(jingle_at, sad_envelope(list.assoc(default="0:1", "sad_env_jingle", m), jingle))
    ]
    mix = if null.defined(bed_r) then
      bed = max_duration(bed_len, sad_play_once(null.get(bed_r)))
      [...mix, sad_delay(bed_at, sad_envelope(list.assoc(default="0:1", "sad_env_bed", m), bed))]
    else mix end
    if list.assoc(default="0", "sad_overlay_announce", m) == "1" then
      # Announce the overlay, then Song B when the overlay ends on its vocals.
      overlay_meta = list.filter(fun (kv) -> snd(kv) != "", [
        ("artist", list.assoc(default="", "sad_overlay_artist", m)),
        ("title", list.assoc(default="", "sad_overlay_title", m)),
        ("media_id", list.assoc(default="", "sad_overlay_media_id", m))
      ])
      marks = if song_b_at < starts_at then
        [(song_b_at, m), (starts_at, overlay_meta), (vocal_at, m)]
      else
        [(starts_at, overlay_meta), (vocal_at, m)]
      end
      add(normalize=false, [sad_metadata_marker(marks), ...mix])
    else
      # Song B first: `add` relays metadata from its first source only.
      add(normalize=false, mix)
    end
  else
    log.severe(label="transition", "Overlay #{uri} could not be resolved; playing Song B without it.")
    on_overlay_event(overlay_item, "failed", 0.)
    add(normalize=false, [sad_delay(measured, b.source), sad_envelope("0:1", a.source)])
  end
end

# Main transition dispatcher used with `cross`.
def sad_transition(~on_overlay_event=fun (_, _, _) -> (), a, b) =
  old_type = list.assoc(default="", "item_type", a.metadata)
  new_type = list.assoc(default="", "item_type", b.metadata)
  # Speech and adverts are never crossfaded with anything.
  segments = ["traffic", "presenter", "advert"]
  if list.assoc(default="", "sad_overlay_uri", b.metadata) != "" then
    sad_overlay_transition(on_overlay_event=on_overlay_event, a, b)
  elsif list.mem(old_type, segments) or list.mem(new_type, segments) then
    # Speech never overlaps music: the next item follows the last sample.
    add(normalize=false, [sad_delay(source.duration(a.source), b.source), sad_envelope("0:1", a.source)])
  elsif old_type == "track" and new_type == "track" then
    sad_music_crossfade(a, b)
  elsif old_type == "track" and new_type == "jingle" then
    # Stand-alone jingle (no following song to overlay): keep the song
    # present under it.
    add(normalize=false, weights=[0.65, 1.0], [a.source, b.source])
  elsif old_type == "jingle" and new_type == "track" then
    add(normalize=false, weights=[1.0, 0.65], [a.source, b.source])
  else
    cross.simple(fade_in=0.5, fade_out=1.0, a.source, b.source)
  end
end
