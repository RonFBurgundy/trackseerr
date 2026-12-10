# RSGain helper for TrackSeerr: listens for TrackSeerr's "Import completed" webhook and runs rsgain on the album folder.
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends rsgain webhook && rm -rf /var/lib/apt/lists/*
ENTRYPOINT ["webhook", "-hooks", "/config/hooks.json", "-verbose", "-port", "9000"]
