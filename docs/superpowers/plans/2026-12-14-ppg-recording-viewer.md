# PPG Recording Viewer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** View, annotate, and download individually stored MAX30102 recordings uploaded through the browser or ESP32.

**Architecture:** FastAPI serves a static Plotly UI and authenticates browser and ESP requests separately. SQLite stores metadata, and each recording's original CSV and generated outputs live under a unique ID in a mounted data directory. One analysis job at a time runs off the request loop to bound Matplotlib concurrency and memory on the small VM.

**Tech Stack:** Python 3.12, FastAPI, uvicorn, SQLite, NumPy, SciPy, pandas, Matplotlib Agg, HTML/CSS/JS, Plotly.js, Docker Compose, Caddy.

**Spec:** User's MAX30102 PPG Recording Viewer brief in this session. Use plain JS, not React/Vite: one screen and no separate build chain. Use Stitch with invented data only, before frontend code.

## Global Constraints

- Preserve the supplied algorithm and CLI options. Server imports without opening windows or initializing the interactive slider.
- Accept up to 10 MB CSV with numeric `ir`; uploads shorter than five seconds get a friendly HTTP 400. Fewer than five detected beats yield null estimates and a warning.
- Preserve the original bytes. Never reuse an upload ID or directory. Confirm deletion in the UI.
- `APP_PASSWORD` only for browser login, `ESP_API_KEY` only for device uploads; no real recordings, identities, or secrets in Stitch, fixtures, or logs.
- Deploy to Azure Ubuntu B1ms (2 GB RAM), with Caddy TLS and persistent `data/`.

## Review Focus

- Sample-rate precedence and unusable host timestamps: fall back without changing the filter formula.
- Cropped recordings: HR/IBI markers stay on the original elapsed-time axis.
- Constant/low or clipped IR: provide finite chart values and signal-quality warnings.
- Failed reanalysis: maintain the last readable result and downloads.
- Simultaneous sidebar refresh or record selection: never render a stale response for the wrong recording or discard an open edit.

### 1. Stitch design

- [x] Generate and review a desktop selected-recording view, plus mobile drawer and empty-state references. Include light/dark treatment, upload error and progress, a single yellow warning banner, and a separate zoom card. Record visual decisions before frontend implementation.

### 2. Analyzer and PNG output

**Files:** `analyze.py`, `tests/test_analyze.py`, `requirements.txt`, `requirements-dev.txt`.

**Interface:** `analyze_file(csv_path, start=None, end=None, fs=None) -> dict`, with arrays `t`, `ppg`, `peaks`, `ibi`, `t_ibi`, `valid_ibi`, `hr`, `hr_smooth`, plus `summary`, `warnings`, `fs`, `duration`, and `total_samples`. `duration` and `total_samples` describe the original recording; `t` is the selected slice on the original clock.

- [x] Add synthetic tests: noisy 1.2 Hz at 200 Hz yields 70–74 bpm; IR-only CSV succeeds; under-five-beat result has a warning and `mean_hr_bpm`, `sdnn_ms`, `rmssd_ms` are null. Assert rate order explicit override > measured > valid host estimate > nominal > 200; a slice starts at the requested offset and `t_ibi` matches `t[peaks[1:]]`; constant IR returns finite PPG and null estimates; low/saturated IR warnings retain the existing thresholds.
- [x] Run `python -m pytest tests/test_analyze.py -q`; expect missing entry point before implementation.
- [x] Refactor ingest, `process(ir, fs)`, and `summarize(ibi, valid, n_peaks)`. Keep the same bandpass, peak criteria, rolling median, and smoothing. Read comment metadata, validate inputs before allocating figures, normalize the sample clock, and share the data/formatting helpers between CLI and server PNGs. Preserve CLI `--window`, `--start`, `--end`, `--no-show` and local interactive viewing, with GUI imports only on the interactive CLI path.
- [x] Rerun analyzer tests and run the CLI with `--no-show` against a temporary synthetic input; expect overview plus three snapshots.

### 3. API, storage, authentication

**Files:** `app/main.py`, `app/storage.py`, `app/auth.py`, `tests/test_api.py`.

- [x] Add API tests for authenticated browser multipart upload and raw ESP upload, duplicate filenames creating distinct IDs, anonymous/incorrect credentials rejected, restart persistence, metadata edits, range changes, all downloads, and deletion. Assert `400` for bad CSV and <5 seconds, bounded upload, and failed reanalysis preserving original and previous derived outputs.
- [x] Run `python -m pytest tests/test_api.py -q`; expect missing app before implementation.
- [x] Implement `POST/GET /api/recordings`, `POST /api/esp/upload`, `GET/PATCH/DELETE /api/recordings/{id}`, `POST /api/recordings/{id}/reanalyze`, and `GET /api/recordings/{id}/download?type=original|analysis_overview|analysis_zoom_zip`. Add browser login/logout endpoints. Use cryptographic comparison of credentials; set signed, expiring HttpOnly, SameSite cookies with Secure on HTTPS, and guard state-changing browser requests. Validate age/gender, restrict IDs to UUIDs, return strict JSON with nonfinite chart values serialized as null, and stage new outputs before publication. Keep `original.csv`, `analysis_overview.png`, `analysis_zoom_start.png`, `analysis_zoom_middle.png`, `analysis_zoom_end.png`, `result.json` per recording. Add a bounded body reader for uploads and cap work in flight.
- [x] Rerun API tests; verify full recording metadata stays stable when the current analysis changes.

### 4. Static viewer

**Files:** `static/index.html`, `static/styles.css`, `static/app.js`, `static/charts.js`.

- [x] Implement the reviewed Stitch layout: searchable newest-first sidebar, selected highlight, item actions, upload button/drop zone, recording title/source/time, editable details, metadata chips and summary tiles, warning/empty/progress/error states, archive and PNG links, and mobile drawer. Poll every 10 seconds without replacing current form contents; protect selection against out-of-order responses.
- [x] Implement x-linked Plotly subplots (PPG + down triangles, HR dots and smooth, valid IBI line plus rejected crosses), elapsed time labels that update on zoom, keyboard-accessible zoom window controls with 10 s default, and reanalysis inputs. Self-host a pinned Plotly bundle so the browser does not contact third parties while viewing recordings.
- [x] Exercise desktop/mobile and light/dark where browser tooling permits. Verify an ESP upload appears without reload and that switching selections during a pending fetch does not render the wrong recording. Report any skipped browser checks explicitly.

### 5. Local end-to-end checks

- [x] Run `python -m pytest -q`. Start uvicorn on loopback using a temporary data folder and throwaway credentials. Log in and use both real HTTP upload paths with synthetic CSV, then verify list, rename, details, reanalysis, downloads, and deletion of only the synthetic fixtures. Stop only the test server started here.

### 6. Deployment and documentation

**Files:** `Dockerfile`, `docker-compose.yml`, `Caddyfile`, `.env.example`, `.dockerignore`, `.gitignore`, `README.md`, `examples/esp32_upload.ino`.

- [x] Package one Python app worker behind Caddy, set Agg and bounded numerical thread counts, and persist app data and Caddy certificates. Expose only the reverse proxy publicly.
- [x] Document local startup, API endpoint behavior, ESP curl, Azure setup (VM, DNS, ports, Docker, env, startup, TLS verification), consistent backup/restore, and a WiFiClientSecure snippet that validates the server certificate, with optional age/gender headers.
- [x] Validate Compose and build/launch locally if Docker is available; never deploy or upload project data externally. Record evidence and limitations. No commit is planned because this workspace has no Git repository and no commit was requested.


## Execution record — 2026-12-14

Implemented directly in this session after user approval, following the latest expanded user specification. Tests were written and observed failing before implementations. Final suite: **27 passed**. Real loopback HTTP/curl and installed-Chrome checks passed. Details, screenshots and limitations: `docs/verification/README.md`.

Stitch designs and review decisions: `docs/design/visual-decisions.md`. No deployment or commit performed. Compose/Caddy syntax validated with project-local standalone tools; Docker Engine was absent, so image build/container launch and backup/restore remain unverified. Interactive CLI GUI and physical ESP32 remain unverified; headless CLI and device HTTP route passed.

Implementation additions for the small VM: 500,000 sample parsing cap in addition to 10 MiB uploads; extrema-preserving overview reduction; an authenticated `/signal` endpoint backed by internal `signal.npz` for bounded full-resolution zoom windows; atomic derived-file generations with SQLite-selected publication and canonical symlinks.

Current public TLS chain verified to ISRG Root X2; example embeds X1 and X2 and deployment instructions require checking the new Caddy chain after DNS cutover.
