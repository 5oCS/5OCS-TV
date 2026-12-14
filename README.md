# 5OCS-TV — ErsatzTV content repo

Media definitions for an ErsatzTV channel. Local assets (bumpers, commercials)
live under `Programming/`; remote-stream YAML files are **generated** from
Dispatcharr (Xtream API) by `tools/sync_dispatcharr.py` + `catalog.yml`.
Edit the catalog, run the sync, then rescan the library in ErsatzTV.

## Layout

| Path | What |
|---|---|
| `catalog.yml` | Source of truth: every series (`series_id`, seasons, dest), movie (`stream_id`), and live stream |
| `tools/sync_dispatcharr.py` | Generator/validator (stdlib-only Python 3.9+) |
| `.env` | Dispatcharr credentials (**gitignored — never commit**) |
| `.env.example` | Template for `.env` |
| `Programming/shows/cartoons/` | Generated episode YAMLs (folder path becomes ErsatzTV tags) |
| `Programming/shows/adult-animated/` | Generated episode YAMLs |
| `Programming/shows/tv-shows/` | Generated episode YAMLs |
| `Programming/shows/movies/` | Generated movie YAMLs (`Christmas/` is a flat collection folder) |
| `Programming/live-tv/` | Hand-listed live streams (also in `catalog.yml`) |
| `Programming/bumpers/`, `commercials/` | Local MP4 assets for ErsatzTV local libraries |

ErsatzTV setup note: point Remote Streams libraries at subfolders of
`Programming/` (e.g. `Programming/shows/tv-shows`), **not** at the repo root —
`catalog.yml` is not a stream definition and would fail parsing. Folder
names become tags, so folder naming is deliberate: pick canonical titles.

## Quick start

```sh
cp .env.example .env   # then fill in Dispatcharr base URL / username / password
chmod 600 .env

python3 tools/sync_dispatcharr.py --refresh search "fall guy"   # find IDs (--refresh before subcommand)
python3 tools/sync_dispatcharr.py sync                          # dry-run: show new/changed
python3 tools/sync_dispatcharr.py sync --apply                  # write changes
python3 tools/sync_dispatcharr.py sync --apply --prune          # also delete managed files no longer expected
python3 tools/sync_dispatcharr.py check                         # validate all YAML (exit 1 on errors)
```

`sync` and `adopt` are dry-run by default; nothing is written or deleted
without `--apply` (`--prune` required for deletions).

## Adding content

1. **Series:** `python3 tools/sync_dispatcharr.py search <name>` → copy the
   EN `series_id` into `catalog.yml`:
   ```yaml
   - title: "Fall Guy"
     series_id: 12345
     dest: "shows/tv-shows/Fall Guy"
     seasons: [1]
   ```
   Prefer `series_id` over name matching (names drift: reboots, punctuation).
2. **Movie:** search prints `stream_id` + container extension; add a `movies:`
   entry with `stream_id`, `container`, and `dest` folder.
3. **Live stream:** add a `live:` entry with `title`, `url`, `dest`,
   `is_live: true`, and `duration: "HH:MM:SS"` (required for scheduling).
   Point `url` at the actual HLS/M3U8 stream, not a wrapper playlist.
4. Run `sync` (dry-run), review, then `sync --apply`. Rescan the library in ErsatzTV.

To adopt a hand-made tree into the catalog: `python3 tools/sync_dispatcharr.py adopt`
(dry-run) / `adopt --apply`.

## Generated YAML format (allowed fields only)

```yaml
url: "http://10.78.90.51:9191/series/<user>/<password>/<episode_id>.<ext>"
is_live: false
title: "Show Name - S01E01 - Episode Title"
```

ErsatzTV rejects unknown properties (e.g. `ffprobe_args`). Live entries add
`duration: "HH:MM:SS"`. Do **not** use Dispatcharr JWT proxy URLs
(`/proxy/vod/...?token=...`) — they expire; Xtream `/series/` +
`/movie/` URLs authenticate by username/password and don't.

## Sync safeguards

- Per-episode container extension comes from Dispatcharr, never assumed.
- Anomalies are reported, not silently skipped: unresolved IDs, zero-episode
  seasons, duplicate episode numbers/URLs, and outlier season counts
  (>40 flagged — e.g. Sabrina’s server-side lumped numbering).
- `--prune` only deletes inside catalog-managed folders and only files not
  in the expected set. Review the dry-run prune list first.

## Known data quirks (server-side, mirrored faithfully)

- Some catalogue entries return **zero episodes** (e.g. Mad About You,
  NewsRadio) — they cannot be added until Dispatcharr populates them.
- Some titles are code-only (`Frasier - S01E01`) because Dispatcharr returns
  no episode names for those series (~330 files).
- Animaniacs (no E60) and DuckTales (no E51) have server-side numbering
  gaps; files follow the server’s `episode_num`.
- A few Season 1s are partial on the server (Cheers 13 eps, George Lopez 4).

## Custom stream selector (ErsatzTV Legacy)

`ersatz/stream-selectors/allowed-codecs.yml` prefers allowed audio codecs
(AC3/EAC3 → AAC → MP3 → anything) instead of the Default selector's
"most channels, first wins" tiebreak — e.g. Home Alone (1990) has DTS 5.1
on stream 1 and AC3 5.1 on stream 2, and the Default selector picks DTS.

Deploy:

1. Copy/symlink it into the Legacy config folder:
   `<config>/scripts/channel-stream-selectors/allowed-codecs.yml`
2. Legacy UI → Channels → edit channel → **Stream Selector Mode: Custom**,
   select the definition.
3. Regenerate/refresh playouts. Verify the generated playout item for
   Home Alone carries `tracks.audio.stream_index: 2` (the AC3 track).

In ErsatzTV Next `channel.json`, keep `normalization.audio.mode: "copy"`
with `copy_formats` limited to `aac`/`ac3`/`eac3`/`mp3` (DTS is not a valid
copy format and will be transcoded to AAC instead).

## Backups (important)

This repo contains only media definitions + assets. **Channels, collections,
and schedules live in ErsatzTV’s own data directory**
(`~/Library/Application Support/ersatztv` on macOS) and are not in git.
Back that directory up separately (and test a restore); the repo alone
cannot rebuild the channel.

## Security

Generated YAMLs embed Dispatcharr credentials (ErsatzTV requires them in the
URL), and credentials are already present in git history. Keep this repo
private; if it is ever shared/pushed anywhere public, rotate the Dispatcharr
password first. `.env` must never be committed.
