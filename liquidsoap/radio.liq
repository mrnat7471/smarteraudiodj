settings.log.level := 3
settings.init.allow_root := true
settings.server.telnet := true
settings.server.telnet.bind_addr := "0.0.0.0"
settings.server.telnet.port := 1234
# Transition buffers are frame-quantised; 20 ms frames keep gain envelopes
# smooth and the transition anchor accurate to one frame.
settings.frame.duration := 0.02

%include "transitions.liq"

# Dashboard "Restart engine": exit cleanly; Docker's restart policy
# (unless-stopped) starts a fresh engine, which then announces itself.
server.register(namespace="sad", description="Restart the engine (Docker brings it back).", "restart",
  fun (_) -> begin
    log.important(label="engine", "Restart requested from the dashboard.")
    thread.run(delay=0.5, fun () -> shutdown())
    "Restarting"
  end)

# A new engine instance has nothing prefetched: release whatever a previous
# instance reserved before the first request is made.
ignore(process.run(timeout=10., "python3 /app/event.py engine engine_started"))

def next_request() =
  # Line 1: the annotated request. Optional lines 2-3: the queue item and URI
  # of an overlay (jingle) to resolve ahead of this item's transition.
  lines = process.read.lines("python3 /app/next_track.py")
  uri = list.hd(default="/app/media/demo/emergency.mp3", lines)
  overlay_key = list.nth(default="", lines, 1)
  overlay_uri = list.nth(default="", lines, 2)
  sad_prefetch_overlay(overlay_key, overlay_uri)
  [request.create(uri)]
end

# Report engine events from a separate thread so a slow backend can never
# block the streaming thread.
def report(item, event, delay) =
  if item != "" then
    thread.run(fast=false, delay=max(0., delay), fun () ->
      ignore(process.run("python3 /app/event.py " ^ process.quote(item) ^ " " ^ process.quote(event))))
  end
end

def played(metadata) =
  item = list.assoc(default="", "queue_item", metadata)
  # `on_track` fires when cross starts reading the incoming item, which is
  # the beginning of the transition window. For a song entering under an
  # overlay, its audible start is sad_song_b_at seconds later.
  delay = float_of_string(default=0., list.assoc(default="0", "sad_song_b_at", metadata))
  report(item, "started", delay)
end

# The current item counts towards `prefetch`: 2 keeps one item resolved
# ahead, so a transition never waits for the backend (with 1, the next item
# is only requested when the transition starts).
radio_queue = request.dynamic.list(id="radio_queue", prefetch=2, next_request)
# Observe the request source directly. The Icecast output exposes only public
# stream metadata and can discard the private queue_item annotation.
radio_queue.on_track(played)

def transition(a, b) =
  sad_transition(on_overlay_event=report, a, b)
end

radio = cross(duration=3.0, transition, radio_queue)
radio = normalize(target=-14.0, radio)
radio = blank.skip(max_blank=8.0, radio)
emergency = single("/app/media/demo/emergency.mp3")
program = fallback(track_sensitive=false, [radio, emergency])

# Encoders only write whitelisted metadata: add AzuraCast's ids so its
# feedback can log each play against the exact library song.
settings.encoder.metadata.export := [
  "artist", "title", "album", "genre", "date", "tracknumber", "comment", "track", "year",
  "dj", "next", "apic", "pic", "metadata_url", "metadata_block_picture", "coverart",
  "media_id", "song_id", "playlist_id"
]

# AzuraCast is the broadcaster: the programme goes at transparent quality to the
# SMARTERaudiodj plugin's harbor input in AzuraCast, which makes it the
# station's AutoDJ (live DJs still take over). Only public metadata is sent;
# AzuraCast logs plays by media_id/song_id.
def public_metadata(m) =
  if list.assoc(default="1", "sad_announce", m) == "0" then
    [] # speech on its own with its "send metadata" toggle off
  else
    keep = ["artist", "title", "album", "media_id", "song_id", "playlist_id"]
    list.filter(fun (kv) -> list.mem(fst(kv), keep), m)
  end
end
program = metadata.map(update=false, strip=true, public_metadata, program)

output = output.icecast(
  # Chained Ogg/Vorbis at maximum quality (~500 kbps, transparent): each
  # track's metadata starts a new chained stream, which AzuraCast's Ogg input
  # accepts. (Chained Ogg/FLAC was rejected with Ogg_decoder.Invalid_stream.)
  %ogg(%vorbis(samplerate=44100, channels=2, quality=1.0)),
  id="smarteraudiodj_output",
  host=environment.get(default="azuracast", "AZURACAST_HOST"),
  port=int_of_string(default=8095, environment.get(default="8095", "SMARTER_FEED_PORT")),
  password=environment.get(default="", "SMARTER_FEED_PASSWORD"),
  mount=environment.get(default="smarteraudiodj", "SMARTER_FEED_MOUNT"),
  name="SMARTERaudiodj",
  description="SMARTERaudiodj AutoDJ feed",
  public=false,
  fallible=true,
  program
)
