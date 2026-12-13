# RSGain helper template

Ready-to-copy files for the ReplayGain recipe in [WEBHOOKS.md](../../WEBHOOKS.md#recipe-replaygain-with-rsgain).

1. Copy `hooks.json` (and `loud.ini` if you want -14 LUFS) into a folder named `rsgain` next to your compose file.
2. In `hooks.json`, replace `change-me` with a secret of your choice.
3. Add the service from `docker-compose.snippet.yml`. Map your music to the same path TrackSeerr uses, and change
   `1000:1000` to the user and group that own your music (TrueNAS apps: `568:568`, Unraid: `99:100`). Then run
   `docker compose up -d rsgain`. The first start takes a minute while it installs RSGain.
4. In TrackSeerr, **Settings > Requests > Notifications**, add a **Webhook**: URL `http://rsgain:9000/hooks/rsgain`,
   **Secret header** = the same secret, and turn on **Import completed (for scripts and tools)**.

Both containers must share a user-defined Docker network (one compose file does this for you). On Docker's default
bridge network, container names don't resolve. Use the host's IP and publish port 9000 instead.

`Dockerfile` is for building your own image instead, so the container doesn't install RSGain each time it starts.
Use `build: ./rsgain` and `user: "1000:1000"` in place of the `image` and `entrypoint` lines.
