#!/usr/bin/env python3
import json, os, sys, urllib.request
base=os.getenv("BACKEND_INTERNAL_URL","http://backend:8000")
request=urllib.request.Request(base+"/api/playout/next/",headers={"X-Playout-Token":os.getenv("LIQUIDSOAP_CALLBACK_TOKEN","")})
def fetch():
    """A few quick attempts before giving up on the backend."""
    import time
    error=None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request,timeout=4) as response: return json.load(response)
        except Exception as exc:
            error=exc; time.sleep(0.5)
    raise error
try:
    data=fetch()
    def clean(value): return str(value or "").replace("\\","\\\\").replace('"','\\"').replace("\n"," ")
    annotations = {
        "artist": data.get("artist"),
        "title": data.get("title"),
        "queue_item": data.get("queue_item"),
        **data.get("playout_metadata", {}),
    }
    encoded = ",".join(f'{key}="{clean(value)}"' for key, value in annotations.items())
    print(f'annotate:{encoded}:{data["uri"]}')
    overlay = data.get("overlay")
    if overlay and overlay.get("uri"):
        # The transition looks the overlay up by the carrier's queue item.
        print(data.get("queue_item") or "")
        print(overlay["uri"])
except Exception as exc:
    print("/app/media/demo/emergency.mp3")
    print(f"next_track error: {exc}",file=sys.stderr)
