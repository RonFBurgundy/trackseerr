# Optional: build your own RSGain image instead of installing at start (see README.md). Run it with user: "<uid>:<gid>".
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends rsgain webhook && rm -rf /var/lib/apt/lists/*
ENTRYPOINT ["webhook", "-hooks", "/config/hooks.json", "-verbose", "-port", "9000"]
