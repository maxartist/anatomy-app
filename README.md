# Anatomy & Physiology app (ap.collegeconnect.biz)

Backup of the code **as it was running** in the `anatomy-app` container on the collegeconnect.biz
EC2 server on 2026-11-28 (including edits made directly inside the container), plus the
change that moves all secrets out of the code into environment variables.

## Secrets / configuration
All secrets come from environment variables, loaded from `/opt/anatomy-runtime/.env`
(root-only, 600) via `docker run --env-file`. See `.env.example` for the names.
There are **no fallback values in code**: the app refuses to start if a required variable is missing,
and admin auto-login / grant API / SSO are disabled when their secret is unset.

Note: an admin-saved `app_password` / `admin_password` in `/data/settings.json` (the persistent volume)
still overrides the env-var passwords, as before.

## Running on the server
```
docker run -d --name anatomy-app --restart unless-stopped -p 5003:5001 \
  -v /opt/anatomy-app-data:/data --memory 419430400 --memory-swap 629145600 \
  --env-file /opt/anatomy-runtime/.env <image>
```
`ops/anatomy-watchdog.sh` is the health watchdog, run every 5 minutes by the systemd timer in `ops/anatomy-watchdog.timer` (installed at `/opt/anatomy-watchdog.sh`). Disk/image cleanup is handled separately by `ops/docker-safe-prune.sh`, which never deletes rollback or live image tags.

## Not in git
- `static/images/` (~224 MB of diagram images, unchanged since the image was built).
  `ops/static_images_manifest.tsv` lists every file with its SHA-256. They exist in the server
  build directory `/opt/anatomy-app-src` and in the Docker images on the server.
  Verify a mounted or restored tree with `python3 ops/verify_static_images.py`.
- Runtime data (`/data`: progress, settings, avatars, TTS cache), backups (`*.bak_*`, `*.pre-*`), env files.

## Progress storage
Live user progress is stored in SQLite at `/data/progress.db` (WAL mode). `progress.json` is kept as a read-only fallback backup and is imported automatically on startup when the database is empty. Re-run or preview the import with:

```
python3 scripts/migrate_progress_to_sqlite.py --dry-run
python3 scripts/migrate_progress_to_sqlite.py
```

The migration never deletes or rewrites `progress.json`. Optional override: `PROGRESS_DB_PATH`.

Rollback before reverting this change: export the live database to JSON, then restore that file only after the old JSON-backed code is running again.

```
python3 scripts/migrate_progress_to_sqlite.py --export --export-path /opt/anatomy-app-data/progress.export.json
```

Do not copy `progress.db` with `cp`/`shutil.copy`; WAL files would be skipped. Use the export command or `sqlite3` `.backup`.
