# Webhooks for scripts and tools

TrackSeerr can call a URL of yours when something happens. The **Import completed** event is meant for scripts and
tools that should work on new files right after TrackSeerr puts them in your library: a ReplayGain tagger, a media
server scan, beets, a backup job.

## Set it up

1. Go to **Settings > Requests > Notifications** and add a **Webhook** channel.
2. Enter your URL. Optionally enter a **Secret header**: TrackSeerr sends it as `X-TrackSeerr-Secret`, so your listener
   can ignore calls that don't carry it.
3. Turn on **Import completed (for scripts and tools)** for that channel, and turn off any events you don't need.

The event fires for downloads that TrackSeerr imports and for manual imports. In Lidarr mode, Lidarr does the importing,
so use Lidarr's own **Connect** settings instead.

## What TrackSeerr sends

A `POST` with a JSON body:

```json
{
  "event": "import_completed",
  "timestamp": "2026-12-10T14:03:22+00:00",
  "data": {
    "schema_version": 1,
    "source": "download",
    "artist": "Hot Chip",
    "album": "A Long Way From Kansas",
    "album_folder": "/music/Hot Chip/A Long Way From Kansas (2027)",
    "imported_paths": [
      "/music/Hot Chip/A Long Way From Kansas (2027)/01 - Intro.flac",
      "/music/Hot Chip/A Long Way From Kansas (2027)/02 - Kansas.flac"
    ],
    "file_count": 2,
    "is_upgrade": false,
    "replaced_paths": [],
    "download_id": "…",
    "request_id": "…",
    "artist_mbid": "…",
    "release_group_mbid": "…"
  }
}
```

| Field | Meaning |
|---|---|
| `schema_version` | `1`. It goes up only if a field changes meaning or goes away; new fields can appear at any time. |
| `source` | `download` or `manual_import`. |
| `album_folder` | The folder the files went into. For multi-disc albums it's the album folder above the disc folders. |
| `imported_paths` | Every file placed by this import. |
| `is_upgrade` / `replaced_paths` | `true` when the import replaced older files, and which ones. |
| `download_id`, `request_id`, `artist_mbid`, `release_group_mbid` | Present when known, otherwise `null`. |

**Paths are TrackSeerr's own paths**, as it sees them inside its container (for example `/music/...`). Mount your music
in your tool's container at the same path, or translate the prefix in your script.

## Recipe: ReplayGain with RSGain

[RSGain](https://github.com/complexlogic/rsgain) writes ReplayGain tags. It has no web listener of its own, so pair it
with [webhook](https://github.com/adnanh/webhook), a small tool that runs a command when a URL is called. Debian ships
both, so a three-line image is enough. TrackSeerr keeps existing ReplayGain tags when it retags or renames files.

Ready-to-copy files: [examples/rsgain](examples/rsgain/).

`Dockerfile`:

```dockerfile
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends rsgain webhook && rm -rf /var/lib/apt/lists/*
ENTRYPOINT ["webhook", "-hooks", "/config/hooks.json", "-verbose", "-port", "9000"]
```

`hooks.json` (in the folder you mount at `/config`; replace `change-me` with your secret header):

```json
[
  {
    "id": "rsgain",
    "execute-command": "/usr/bin/rsgain",
    "trigger-rule-mismatch-http-response-code": 403,
    "pass-arguments-to-command": [
      { "source": "string", "name": "easy" },
      { "source": "payload", "name": "data.album_folder" }
    ],
    "trigger-rule": {
      "and": [
        { "match": { "type": "value", "value": "import_completed", "parameter": { "source": "payload", "name": "event" } } },
        { "match": { "type": "value", "value": "change-me", "parameter": { "source": "header", "name": "X-TrackSeerr-Secret" } } }
      ]
    }
  }
]
```

`docker-compose.yml` excerpt:

```yaml
  rsgain:
    build: ./rsgain
    volumes:
      - ./rsgain:/config
      - /mnt/user/music:/music   # same path TrackSeerr uses for your library
```

Then set the TrackSeerr webhook URL to `http://rsgain:9000/hooks/rsgain` (both containers on the same Docker network).

`rsgain easy` rescans the whole album folder, so album gain is right even when only one song was upgraded. It writes
ReplayGain 2.0 tags aimed at -18 LUFS by default. Don't add `--skip-existing` here: new downloads often carry tags from
a different scanner, and RSGain would keep those.

To aim for a different loudness, such as -14 LUFS, put a preset file in your `/config` folder, for example
`/config/loud.ini`:

```ini
[Global]
TargetLoudness=-14
```

and add `{ "source": "string", "name": "-p" }, { "source": "string", "name": "/config/loud.ini" }` after `easy` in
`hooks.json`.

Check the result with `docker logs rsgain` after the next import.
