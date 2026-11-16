#!/usr/bin/env python3
"""Report a playout event to Django.

    event.py <queue_item>                 track started (previous one finished)
    event.py <queue_item> started         same as above
    event.py <queue_item> overlay_started an overlay (jingle) began
    event.py <queue_item> overlay_finished
    event.py <queue_item> failed
"""
import json, os, sys, urllib.request
item=sys.argv[1] if len(sys.argv)>1 else ""
event=sys.argv[2] if len(sys.argv)>2 else "started"
if not item: raise SystemExit(0)
state="/app/playout-state/current-item"
def post(queue_item,event):
    body=json.dumps({"queue_item":queue_item,"event":event}).encode()
    req=urllib.request.Request(os.getenv("BACKEND_INTERNAL_URL","http://backend:8000")+"/api/playout/event/",data=body,headers={"Content-Type":"application/json","X-Playout-Token":os.getenv("LIQUIDSOAP_CALLBACK_TOKEN","")})
    with urllib.request.urlopen(req,timeout=5): pass
try:
    if event=="engine_started":
        post(None,event)
        try: os.remove(state)
        except OSError: pass
        raise SystemExit(0)
    if event!="started":
        # Overlays run alongside the current item and do not replace it.
        post(item,event)
        raise SystemExit(0)
    try: previous=open(state).read().strip()
    except OSError: previous=""
    if previous and previous!=item: post(previous,"finished")
    post(item,"started")
    with open(state,"w") as out: out.write(item)
except SystemExit: raise
except Exception as exc: print(f"event callback error: {exc}",file=sys.stderr)
