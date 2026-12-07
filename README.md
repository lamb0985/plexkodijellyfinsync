![Plex Kodi Jellyfin Sync banner](assets/banner.png)

# Plex Kodi Jellyfin Sync

Sync movie and TV playback progress and watched status among **Plex, Kodi, and Jellyfin**. The container runs a sync, waits 15 minutes, then runs the next one. Flask serves the Web UI, API, and Plex webhook on port 5000. Web requests are queued and coalesced while a sync is running; one follow-up sync processes the latest state.

![Sync icon](assets/icon.svg) Plex, Kodi, and Jellyfin use the same media files. The sync script matches items by relative media path, compares each platform against its previous snapshot, and applies a single detected change to the others. Conflicting changes are reported and left for review. On Deck | Next Up is reserved for unwatched TV episodes; an unwatched movie is not labeled Next Up.

## Web UI

- `/` and `/dashboard` serve the playback Dashboard. **Continue Watching | In Progress** and **On Deck | Next Up** appear as compact rows with a title beside three platform progress columns. In-progress items show `current / duration`; unwatched episodes show `Next Up / duration`. Video file paths and duplicate percentages are omitted.
- `/logs` shows the recent colored sync output and a live log feed, with **Jump to latest**. There is no command input. Manual sync output uses the available log viewport width; unattended syncs default to 160 columns.
- Clicking **Status** or **Env** opens a dialog containing the corresponding page. Their direct URLs, `/status-page` and `/env`, still work.
- Every page displays the supplied banner linked to the project's GitHub home page. The header also has Continue Watching, On Deck, and Platforms Aligned counts, plus Dashboard, Logs, Status, Env, Sync, and Reset controls that wrap in narrow Organizr frames. Platforms Aligned counts visible saved items whose Plex, Kodi, and Jellyfin status agrees and whose resume positions differ by no more than one second; it does not compare every saved field.
- Dashboard playback rows use official platform icon files. The name and progress accents are Plex gold `#F7C600`, Kodi cyan `#00D5FF`, and Jellyfin purple `#D372FF`. These do not change the Rich/ANSI log colors.
- The Web UI chrome uses Dracula Classic colors. The supplied banner and platform accents retain their own colors.

## Connections

| Platform | Authentication and read/write methods |
| --- | --- |
| Plex | Server URL and `PLEX_TOKEN`; PlexAPI reads library items and On Deck, with Plex progress endpoints for updates. |
| Kodi | MariaDB credentials for video items and bookmarks, plus authenticated JSON-RPC for the Kodi WebUI. |
| Jellyfin | Server URL and `JELLYFIN_TOKEN` / `JELLYFIN_USER_ID`; an invalid token can be refreshed with `JELLYFIN_USER` and `JELLYFIN_PW`. Jellyfin user item and user-data endpoints read and update playback state. |

The active settings are listed in [`app/config/.env-template`](app/config/.env-template). Copy it to a host-mounted `/config/.env`, fill in your own credentials, and set the three media roots so the same file resolves to the same relative path on each platform. The template no longer lists unused Flask URL variables, including the nonexistent `/cachereset` route; existing host `.env` files are not rewritten by this documentation update. Keep `/config/.env` and the state JSON out of Git.

## Docker Compose

Edit the host paths in [`docker-compose.yml`](docker-compose.yml), then run:

```sh
docker compose up -d
docker logs -f plexkodijellyfinsync
```

The example Compose file mounts only host `/config`, `/logs`, and `/scripts` directories; `/app` comes from the image. On each container start, the entrypoint refreshes `/scripts/plexkodijellyfinsync.py` from the image. The Flask server and dashboard run from `/app/scripts`, so pulling an older image restores their earlier versions without overwriting host-mounted web files. Local edits to the mounted main script will be overwritten on startup; edits to `/scripts/flask-webhook.py` or `/scripts/dashboard.html` do not affect the image-served Web UI. If an existing container mounts `/app`, remove that mount before updating. After pulling an image, recreate the container to use it. Preserve your own `/config/.env` and `/config/.last_sync_state.json`. Docker checks the local `/healthz` endpoint every 30 seconds; the entrypoint exits for Docker to restart if the Flask process dies or stops responding.

### HTTP endpoints

| Method | Path | Current behavior |
| --- | --- | --- |
| GET | `/`, `/dashboard` | Playback Dashboard. |
| GET | `/logs` | Colored recent and live sync output. |
| GET | `/status-page` | Saved-state page, also displayed in the Status dialog with `?modal=1`. |
| GET, POST | `/env` | View and save `/config/.env`, also displayed in the Env dialog with `?modal=1`. Always requires the configured credentials; POST checks its form token and file version. |
| GET | `/status` | Saved-state JSON; returns 404 when the state file does not exist. |
| GET | `/api/logs` | Recent tail of the Flask log, up to 256 KiB. |
| GET, POST | `/sync` | Queue a manual sync; overlapping requests are coalesced into a follow-up run. |
| GET, POST | `/reset` | Clear saved sync state and queue a sync; returns 409 if a sync is running. |
| POST | `/plex` | Receive a Plex webhook; pause, stop, scrobble, and view events queue a sync. |
| GET | `/healthz` | Local web server liveness probe used by the Docker health check; accessible without UI authentication. |

The Web UI also fetches `/brand-banner.png`, `/platform-icon/<name>` (plex, kodi, jellyfin), `/ui-theme.css`, `/ui-modal.js`, and `/webui-summary.js`. Socket.IO carries log-width reporting and live log updates; it does not accept commands. `/tracker` and `/cachereset` are not routes. Configure the Plex webhook to point to the container's reachable `http://YOUR_HOST:5000/plex` address.

## Edit the environment file in the Web UI

Click **Env** to open its dialog, or open `/env` directly. The page displays the complete mounted `/config/.env` file for editing, including passwords and tokens, and saves it without rearranging comments or blank lines. It requires HTTP Basic authentication using `FLASK_USERNAME` and `FLASK_PASSWORD` from `/config/.env` (or the authenticated session when `FLASK_WEBUI_AUTH=true`). Set both to your own nonempty values before opening the editor; the built-in `admin` / `changeme` fallback cannot access it. Restart the container after saving to apply the settings. Keep the page private and use HTTPS through a reverse proxy if accessing it beyond your trusted network.

By default, the other Web UI and API routes do not require Basic authentication. Anyone who can reach port 5000 can read the status and logs or trigger Sync and Reset. To require the same credentials for all routes except the Plex webhook, add this line to your host's `/config/.env` alongside `FLASK_USERNAME` and `FLASK_PASSWORD`:

```dotenv
FLASK_WEBUI_AUTH=true
```

Then restart the container. Your browser will prompt for those credentials when visiting `/`. `POST /plex` remains available to Plex without Basic authentication. To return to the default Web UI access behavior, set `FLASK_WEBUI_AUTH=false` and restart; `/env` always requires credentials. Do not expose port 5000 directly to untrusted networks.

See the [Changelog](CHANGELOG.md) for the exact edits and verification in each documented update.

## Notes

- The Rich console output retains the connection messages, On Deck | Next Up, each platform's Continue Watching or In Progress table, comparison, and results.
- The Web UI renders the Rich colors from web-triggered syncs and sizes new output to the current log panel width. Resizing does not reflow earlier log lines; narrow windows can scroll horizontally.
- Sync state is stored at `SYNC_STATE_FILE` (normally `/config/.last_sync_state.json`).
- A renamed movie file can retain its saved sync history when a single playable replacement is found in the **same library and movie folder**. Saved progress or watched status is restored on the replacement if its new library IDs start unwatched. If restoration fails or a saved item cannot yet be resolved, the old path stays in state for another attempt. A `movies/` item is never matched to a `4k/` item solely because both folders have the same TMDB tag. Trailer files are ignored as replacement candidates. If the old HD path is unresolved, it cannot stop a separate 4K item from syncing.
- Web requests use a single pending marker in `/config/.sync_requested`. Requests received during a run yield one follow-up run; the marker survives a web process restart until that run finishes. Individual platform update failures are listed at the end of the run and do not stop the container.
- The source here excludes private `.env` files and runtime logs. The template lists settings read by the current application; removing obsolete template entries does not edit an existing host `.env` file.
- `assets/banner.png` is the README banner; the identical `app/scripts/brand-banner.png` is served by the container. `assets/banner.svg` embeds the same PNG as a compatibility image, not editable vector paths. `assets/icon.svg` is the small README icon and `assets/icon-32.png` is an optional 32-pixel export.
- See [LICENSE](LICENSE) for the MIT license. Plex, Kodi, and Jellyfin names and logos belong to their respective owners; this independent project is not affiliated with them.
