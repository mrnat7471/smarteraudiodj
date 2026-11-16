FROM savonet/liquidsoap:v2.3.3
USER root
RUN apt-get update && apt-get install -y --no-install-recommends python3 curl netcat-openbsd && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY radio.liq transitions.liq next_track.py event.py preview_server.py ./
RUN chmod +x next_track.py event.py && mkdir -p /app/playout-state
CMD ["liquidsoap", "/app/radio.liq"]

