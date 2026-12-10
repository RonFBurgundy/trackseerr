# RSGain helper template

Ready-to-copy files for the ReplayGain recipe in [WEBHOOKS.md](../../WEBHOOKS.md#recipe-replaygain-with-rsgain).

1. Copy `Dockerfile`, `hooks.json` (and `loud.ini` if you want -14 LUFS) into a folder named `rsgain` next to your
   compose file.
2. In `hooks.json`, replace `change-me` with a secret of your choice.
3. Add the service from `docker-compose.snippet.yml`, with your music mapped to the same path TrackSeerr uses, and run
   `docker compose up -d --build rsgain`.
4. In TrackSeerr, **Settings > Requests > Notifications**, add a **Webhook**: URL `http://rsgain:9000/hooks/rsgain`,
   **Secret header** = the same secret, and turn on **Import completed (for scripts and tools)**.

Both containers must share a user-defined Docker network (one compose file does this for you). On Docker's default
bridge network, container names don't resolve; use the host's IP and publish port 9000 instead.
