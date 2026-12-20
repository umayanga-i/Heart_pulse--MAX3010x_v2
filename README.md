# Pleth — MAX30102 PPG recording viewer

Private browser viewer and ESP32 CSV upload service for **https://pleth.umayanga.dev**. FastAPI serves plain HTML/CSS/JS and a local Plotly.js 3.4.0 bundle (from pinned plotly Python 6.6.0). SQLite and uploaded files persist together in the `app_data` volume. There is no frontend build step.

The research algorithm remains in `analyze.py`: second-order 0.5–5 Hz Butterworth, `filtfilt`, inversion, normalization, original peak criteria, IBI rejection and 10-beat smoothing. PRV from PPG is not ECG-HRV. Estimates are research outputs; the app does not classify diagnoses, motion artifacts or ectopic beats.

## Analysis versions

Open an uploaded recording and use the **V1 / V2 / V3** panel above its details. Each switch processes the original CSV again, keeps the applied analysis range, and replaces the interactive plots and downloadable PNGs. New uploads and newly opened recordings default to V3. You can switch versions while viewing a recording; a failed switch retains the previous result.

- **V1 — `analyze.py`:** zero-phase waveform and beat/IBI analysis, preserving the existing dashboard view.
- **V2 — `analyze_v2.py`:** its 60 Hz monitor-style view, with HR/IBI calculated from the zero-phase signal. Display markers are aligned to the causal waveform.
- **V3 — `analyze_v3.py`:** the attached monitor-conversion code, using a causal 0.5–5 Hz band-pass, inversion, 60 Hz resampling, and integer counts scaled to mean 90 / SD 37. Invalid samples are blank. The overview and default 10-second zoom show pleth. Mean HR, SDNN, RMSSD and accepted/rejected interval counts are calculated separately with V1 on the same selected range; they never use the causal waveform for beat timing.

V1 and V2 currently contain identical script code; the dashboard selects their analysis and monitor views respectively. V3 shares its conversion function between the CLI and dashboard, with an additional constant-signal guard. Monitor counts are uncalibrated. Full ZIP exports include the selected version and, for V2/V3, `monitor_style.csv` with elapsed seconds, sample index, counts and validity. Original uploads are preserved.

Open a recording’s three-dot menu and choose **Subject details** to add or edit subject data in a dialog. Use **Save details** (or **Save & export all data**) to save, and **Close ×** or Escape to dismiss it.

The Analysis version panel sits directly above Pulse plot. In **Settings**, **Hide analysis warnings** hides filter/signal notices and remembers the preference in this browser; upload and connection errors remain visible. Hover or keyboard-focus a metric card to read its meaning.

## Estimated SpO₂

The top summary shows Mean HR, mean linear SpO₂ estimate, and Beats used / rejected. SDNN/RMSSD remain calculated in analysis exports. **Estimated SpO₂** is collapsed by default; expand it to inspect both formulas and the graph. Successful estimates omit the detailed status paragraph; unavailable-data messages remain visible when expanded.

The SpO₂ section uses the supplied ratio-of-ratios algorithm on paired `red` / `ir` data and strictly increasing `host_time` timestamps in seconds. It derives sampling frequency from the median timestamp difference, applies a second-order 0.5–5 Hz zero-phase filter, and calculates AC standard deviation / DC mean in 5-second windows with 1-second steps. Both `110 − 25R` and `−45.060R² + 30.354R + 94.845` appear with mean/min/max and a graph, in all analysis versions and for the selected range. Plot times are elapsed seconds from the first timestamp.

These are uncalibrated estimates, not measurements for medical decisions. Formula outputs are not clipped; the chart auto-scales so extrapolated values remain visible. Windows with constant, nonpositive, saturated or discontinuous samples are excluded. Missing columns, invalid timestamps or insufficient data show an unavailable message while preserving the PPG analysis. Estimates are included in exported analysis JSON. Existing recordings recalculate when opened to populate this section.

## Reading the dashboard metrics

The MAX30102 detects changes in blood volume in your finger. The time between two consecutive pulse peaks is an **inter-beat interval (IBI)**, measured in milliseconds (ms). Even at a steady average heart rate, these intervals can vary. The dashboard measures **pulse rate variability (PRV)** from the optical signal, not heart rate variability (HRV) measured by an ECG.

| Dashboard metric | What it tells you |
| --- | --- |
| **Mean HR** (bpm) | Average pulse rate in beats per minute: 60,000 divided by the mean accepted IBI in ms. |
| **SDNN** (ms) | How much the intervals vary across the whole analyzed period. Short for *standard deviation of normal-to-normal intervals*, calculated here as the sample standard deviation of accepted IBIs. |
| **RMSSD** (ms) | How much intervals change from one to the next. Short for *root mean square of successive differences*. It emphasizes short-term variation. |
| **Beats used / rejected** | How many intervals the analysis included or excluded. The separate **detected** count refers to pulse peaks, not intervals. |

### Example: SDNN versus RMSSD

Suppose six pulse peaks give five accepted intervals: **800, 850, 780, 820, 810 ms**. The mean interval is 812 ms, so Mean HR is **73.89 bpm**.

- **SDNN = 25.88 ms** measures how spread out the five intervals are around 812 ms.
- **RMSSD = 47.70 ms** uses the four successive changes: +50, −70, +40 and −10 ms. Square each change, average the squares, then take the square root: `√((50² + 70² + 40² + 10²) / 4)`.

Reordering the same intervals leaves SDNN unchanged but can change RMSSD.

### Why intervals are rejected

A reading of **68 / 4** means the analysis used 68 of 72 intervals (94.4%) and rejected four. The dashboard shows **73 detected** because the first peak starts the first interval. Red crosses on the IBI chart mark rejected intervals.

[The analyzer](analyze.py#L145-L167) compares each interval with the median of up to five intervals centered on it. It rejects an interval if it differs from that median by **20% or more**. For a median of 800 ms, 850 ms passes, but 640 ms and 960 ms are both rejected. The dashboard needs at least five detected peaks and two accepted intervals to report Mean HR, SDNN and RMSSD.

Movement, poor finger contact, missed or extra peaks, and genuine rhythm changes can all affect the count. **Rejection is a filtering decision, not a diagnosis.** The analyzer removes rejected intervals before calculating RMSSD, so it can compare intervals on opposite sides of a rejected gap.

### Comparing recordings

Keep your finger still, use consistent pressure and compare recordings of the same duration under similar resting conditions. Check the waveform and rejected intervals before interpreting a change. Noise can inflate variability, so higher values are not necessarily better. SDNN is especially sensitive to recording length: avoid comparing a 90-second result directly with a five-minute or 24-hour reference value.

## Run locally with Python 3.12

On Ubuntu 24.04, install Python support if needed (`sudo apt install python3.12-venv`). From the project directory:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
cp -n .env.example .env
chmod 600 .env
```

Edit `.env` and replace all three secret placeholders with **different** values. Run `openssl rand -hex 32` separately for each secret, then paste the values into `.env`. Use hex values so they are valid in both a shell and Compose's dotenv parser. `.env` is ignored by Git and Docker. Keep `COOKIE_SECURE=false` for loopback HTTP only.

```bash
set -a
source .env
set +a
uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

Open http://127.0.0.1:8000 and use `APP_PASSWORD`. Stop with Ctrl+C. For a project environment created using `uv venv`, use `uv pip install --python .venv/bin/python -r requirements-dev.txt` instead of pip if pip is absent.

CLI still works, including headless PNG output:

```bash
python analyze.py file.csv --no-show
python analyze.py file.csv --start 30 --end 120 --window 10 --no-show
python analyze.py file.csv --window 15
```

Interactive CLI needs Tk (usually `python3-tk`) or another installed GUI backend via `PPG_GUI_BACKEND`. GUI support is not needed by the server or Docker. Module imports and `--no-show` always use Agg.

## CSV and resource limits

### What the ESP saves

The ESP v2 firmware saves **raw red and infrared (IR) readings** from the MAX30102. It does not smooth, normalize, or filter the signal before writing the CSV.

- **On the ESP:** [Sensor averaging is disabled](examples/device/ppg_recorder_v2/ppg_recorder_s3/ppg_recorder_s3.ino#L599). The firmware [reads the 18-bit values and stores them in RAM](examples/device/ppg_recorder_v2/ppg_recorder_s3/ppg_recorder_s3.ino#L390-L419). Saturated and low-IR readings are counted for diagnostics, not removed from the CSV.
- **In the CSV:** Each row has `host_time,idx,red,ir`. Despite its name, [`host_time`](examples/device/ppg_recorder_v2/ppg_recorder_s3/ppg_recorder_s3.ino#L288-L296) is calculated from the sample index and configured sample rate, not measured separately for each sample.
- **On the server:** [The analysis code](analyze.py#L144-L149) applies a **0.5–5 Hz band-pass filter** to the IR signal, inverts it, and normalizes it for analysis. This does not change the original CSV.

### Accepted CSV format

```csv
# fs_measured=198.7 fs_nominal=200
idx,host_time,ir
0,0.000,100000
1,0.005,100120
```

Only `ir` is required and every value must be finite and numeric. Headers beginning `#` are parsed as whitespace-separated `key=value` pairs. `idx`, `host_time` and `red` are optional. Rate order: explicit Python `fs` override → measured header → strictly increasing finite host timestamps with plausible estimated rate → nominal header → 200 Hz. Supported rates are greater than 10 and at most 5000 Hz. The CSV sample counter defines elapsed time if valid; otherwise consecutive sample times are used.

Uploads must contain at least 5 seconds and fit within **10 MiB (10,485,760 bytes)**. An additional **500,000 sample** cap bounds parsing/plotting memory on the 2 GB VM (about 41 minutes at 200 Hz; the byte limit may be reached earlier). Split longer sessions before upload. Fewer than five detected beats is saved with a warning and null estimates. Constant IR becomes a finite zero waveform; low IR (<20,000 mean) and saturation (≥262143 maximum) retain the research thresholds.

One job runs at a time, with at most two upload/reanalysis requests admitted; a full queue returns 503 with `Retry-After`. The frontend sends at most about 8,002 waveform points and 8,000 markers/intervals per series. Overview downsampling retains local extrema. The separate Zoom fetches full-resolution segment data, also bounded for very large windows. Neither display path changes the analysis or summaries.

Cropped analysis retains the original elapsed clock and full recording duration/sample count. `analyze_file()` returns full arrays, including original-index peaks; browser responses use exact `peak_t`/`peak_ppg` marker coordinates with display reduction. Chart traces and warnings follow the selected range.

## API and curl examples

All browser routes use a signed, 12-hour HttpOnly, SameSite=Strict cookie. Production uses Secure cookies. Mutations, including login, require `X-Requested-With: Pleth`; cross-origin requests are rejected. The ESP key works only on the device upload route. Five failed attempts per IP per minute temporarily block login or ESP key checks separately. Rate-limit buckets are process-local and reset on restart. Do not put keys in URLs or logs.

| Method and path | What it does |
| --- | --- |
| `GET /healthz` | Public readiness check; returns `{"status":"ok"}` without recording information. |
| `POST /api/login` | Checks JSON `{password}` and sets the browser session cookie. |
| `POST /api/logout` | Clears the browser cookie. |
| `POST /api/recordings` | Uploads multipart `file`; optional `name`, `subject_name`, `age`, `height_cm`, `weight_kg`, `gender`, `notes`. Returns 201 and a unique ID. |
| `POST /api/esp/upload` | Accepts raw CSV plus `X-API-Key`; optional device/subject/age/gender/filename headers. Returns 201 and an ID. |
| `GET /api/recordings` | Lists saved recordings, newest first, with metadata and current summary values. |
| `GET /api/recordings/{id}` | Returns subject details and display-sized chart data, summary and warnings under `analysis`. |
| `PATCH /api/recordings/{id}` | Renames or changes `subject_name`, `age`, `height_cm`, `weight_kg`, `gender`, `notes`; omitted fields stay unchanged. |
| `POST /api/recordings/{id}/reanalyze` | Applies JSON `{start,end}` in seconds; null clears a boundary. Failed analysis preserves the previous files/result. |
| `GET /api/recordings/{id}/signal?start=0&window=10` | Extra viewer endpoint: reads the requested waveform window and exact detected peaks. |
| `GET /api/recordings/{id}/download?type=original` | Downloads the exact uploaded CSV bytes. |
| Same download path, `type=analysis_overview` | Downloads the overview PNG. |
| Same download path, `type=analysis_zoom_zip` | Downloads start/middle/end zoom PNGs in a ZIP. |
| Same download path, `type=all` | Exports one recording: original CSV, saved subject details in JSON/CSV (height in cm, weight in kg), analysis JSON, full-resolution waveform CSV/NPZ, and all PNGs. Use **Save & export all data** in Subject details to save edits before downloading. |
| `DELETE /api/recordings/{id}` | Permanently removes that recording's metadata and files. The UI asks for confirmation. |

IDs must be UUID4. Age is an integer 0–120; gender is `male`, `female`, `other` or `unspecified`. UTC upload times are displayed in the browser's local timezone. ESP uploads use the device filename without the CSV extension as the portal name: `X-Filename: r0025.csv` appears as `r0025`. Without a filename, the name defaults to `ESP_<deviceid>_<YYYY-MM-DD_HH-MM-SS>` (UTC).

Run examples in a trusted terminal. Use a temporary cookie file with permissions 600; do not save credentials in shell history. With local `.env` already loaded:

```bash
BASE=http://127.0.0.1:8000
COOKIE_FILE=$(mktemp)
# Feed the password over stdin rather than placing it in a curl argument.
python -c 'import json,os; print(json.dumps({"password":os.environ["APP_PASSWORD"]}))' |
  curl --fail-with-body -c "$COOKIE_FILE" -H 'X-Requested-With: Pleth' \
    -H 'Content-Type: application/json' --data-binary @- "$BASE/api/login"
curl --fail-with-body -b "$COOKIE_FILE" -H 'X-Requested-With: Pleth' \
  -F file=@file.csv -F subject_name=Demo -F age=25 -F gender=unspecified "$BASE/api/recordings"
curl --fail-with-body -b "$COOKIE_FILE" "$BASE/api/recordings"
```

Copy an ID from the response:

```bash
RECORDING_ID=replace-with-returned-uuid
curl --fail-with-body -b "$COOKIE_FILE" -X PATCH -H 'X-Requested-With: Pleth' \
  -H 'Content-Type: application/json' -d '{"name":"Resting session","notes":"Seated"}' \
  "$BASE/api/recordings/$RECORDING_ID"
curl --fail-with-body -b "$COOKIE_FILE" -H 'X-Requested-With: Pleth' \
  -H 'Content-Type: application/json' -d '{"start":5,"end":20}' \
  "$BASE/api/recordings/$RECORDING_ID/reanalyze"
curl --fail-with-body -b "$COOKIE_FILE" -o overview.png \
  "$BASE/api/recordings/$RECORDING_ID/download?type=analysis_overview"
```

ESP upload requested example (replace the placeholder with the device key):

```bash
curl -X POST -H "X-API-Key: ..." -H "X-Age: 25" -H "X-Gender: male" \
  --data-binary @file.csv https://pleth.umayanga.dev/api/esp/upload
```

For local testing change the URL to `http://127.0.0.1:8000/api/esp/upload`. Same filename uploaded twice creates two records. A lost response can leave a successful upload on the server; check the list before retrying to avoid duplicates.

## Docker locally

Docker Engine and Compose v2 are prerequisites. To test just the app over loopback, without requesting public certificates:

```bash
# After preparing .env as above:
docker compose build app
docker compose run --rm --no-deps --service-ports \
  -p 127.0.0.1:8000:8000 -e COOKIE_SECURE=false app
```

This uses the persistent volume. Production Compose publishes only Caddy's ports 80/443. Do not add a public app port. Both containers have memory limits and bounded logs; the Python process runs as UID 10001 with a single worker and numerical threads limited to one.

## Azure Ubuntu 24.04 deployment

These steps are for you to run. No Azure resources or deployment were created by the implementation session. Creating a VM incurs Azure charges.

1. In Azure Portal, create a resource group and Linux VM: **Ubuntu Server 24.04 LTS**, **Standard B1ms** (1 vCPU, 2 GB), a **30 GB Standard SSD** OS disk, SSH public-key authentication, and a **Standard static public IPv4**. Choose a nearby region. Store your SSH private key securely.
2. In the VM's Network Security Group, allow TCP **80** and **443** from the internet, and TCP **22** from **your own public IP**. Do not allow 8000. If using UFW, apply corresponding rules before enabling it so SSH remains reachable.
3. In your DNS provider, create **A** record **`pleth`** → the VM's **static public IP**. For Cloudflare, select **DNS only (grey cloud)** for this subdomain. Remove conflicting A/AAAA/CNAME records; do not leave an AAAA record pointing elsewhere. Wildcards and an existing proxied subdomain must not override this record. Direct DNS makes Caddy's public certificate the chain validated by the ESP.
4. Connect from your computer:

```bash
ssh azureuser@YOUR_VM_STATIC_IP
```

5. Install Docker from its official repository on this fresh Ubuntu VM:

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF_DOCKER
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: noble
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF_DOCKER
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo docker compose version
mkdir -p ~/pleth
```

6. From a **local terminal in this project**, copy source only (exclude recordings, secrets, environments and Git):

```bash
rsync -av --exclude=.git --exclude=.venv --exclude=.env --exclude=data \
  --exclude=.aws --exclude=.codex --exclude=.agents --exclude=.claude \
  --exclude=__pycache__ --exclude=.pytest_cache ./ azureuser@YOUR_VM_STATIC_IP:~/pleth/
```

7. Back on the VM, create and edit configuration. `cp -n` preserves an existing `.env`:

```bash
cd ~/pleth
cp -n .env.example .env
chmod 600 .env
openssl rand -hex 32
openssl rand -hex 32
openssl rand -hex 32
nano .env
```

Paste the three independent generated values into `APP_PASSWORD`, `ESP_API_KEY`, `SESSION_SECRET`. Keep `DOMAIN=pleth.umayanga.dev`. Compose always sets Secure cookies and `/app/data`; the development `COOKIE_SECURE`/`DATA_DIR` entries in `.env` do not override those production settings.

8. Check DNS and configuration, then start:

```bash
nslookup pleth.umayanga.dev
# The answer must contain YOUR_VM_STATIC_IP, not a Cloudflare proxy IP.
sudo docker compose config --quiet
sudo docker compose build app
sudo docker compose run --rm --no-deps caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
sudo docker compose up -d
sudo docker compose ps
sudo docker compose logs --tail=50 app caddy
```

`config --quiet` validates without printing secrets. Caddy obtains and renews HTTPS certificates and redirects HTTP to HTTPS; keep port 80 accessible. First launch may take a minute. Do not use a public IP URL for browser sign-in; use the HTTPS domain.

9. Verify health and certificate:

```bash
curl --fail https://pleth.umayanga.dev/healthz
openssl s_client -connect pleth.umayanga.dev:443 -servername pleth.umayanga.dev \
  -verify_hostname pleth.umayanga.dev -verify_return_error -showcerts </dev/null
# From your local project checkout, restrict trust to the roots embedded in the ESP example:
openssl s_client -connect pleth.umayanga.dev:443 -servername pleth.umayanga.dev \
  -verify_hostname pleth.umayanga.dev -verify_return_error \
  -CAfile examples/isrg-roots.pem </dev/null
```

Expect verification code 0. Open the website, log in, upload a synthetic CSV, and test the physical ESP after confirming its clock and CA chain. If Caddy cannot issue a certificate, check DNS, conflicting AAAA records, NSG/UFW 80/443, and logs. Do not repeatedly recreate certificate volumes during troubleshooting.

## ESP32 certificate and example

[`examples/esp32_upload.ino`](examples/esp32_upload.ino) uses `HTTPClient`, `WiFiClientSecure::setCACert`, NTP before TLS, and stream uploads so a large CSV need not be copied into a String. Add it to the existing sensor sketch, replace WiFi/key placeholders, and pass an SD `File` plus its size to `uploadCsv`. For a failed request, retain the SD file and retry later with backoff; fix credential/CSV errors before retrying. A 201 response confirms a saved recording.

The public domain was inspected on **2026-12-14 (Asia/Colombo)**, before this app's deployment. It resolved to `104.21.68.180` and presented an existing certificate with issuer **Let's Encrypt YE2**, verified to **ISRG Root X2**. This observation is about the current public endpoint, not this app. Change the `pleth` DNS record to your VM with proxy off during deployment.

The snippet embeds **both ISRG Root X1 and X2**, obtained from the system trust store and supplied separately as `examples/isrg-roots.pem`. Caddy explicitly uses Let's Encrypt and prefers an available X1 chain; the bundle supports the currently observed X2 chain too. Root/intermediate choices can change. `openssl s_client -showcerts` displays the served intermediates; the trust root is often omitted, so inspect the verification depth and confirm using `-CAfile` rather than assuming the last served certificate is the root.

When a CA chain changes: download the appropriate root from [Let's Encrypt's official certificate page](https://letsencrypt.org/certificates/), inspect it with `openssl x509 -in root.pem -noout -subject -issuer -fingerprint -sha256`, verify the domain with that CA, update the PEM bundle in the sketch and `examples/isrg-roots.pem`, and flash/test the ESP again. Leaf renewal normally needs no firmware change if its chain still reaches an embedded root. Never replace validation with `setInsecure()`.

## Consistent backup and restore

All app state is in Compose volume **`pleth_app_data`**: SQLite, original CSVs, current outputs and internal derived generations. Canonical PNG/JSON names are symlinks to a complete generation. `signal.npz` is an internal full-resolution zoom cache. Keep the whole directory together, preserving symlinks; do not copy a running SQLite file independently of recordings.

Stop both services to obtain a consistent backup; uploads are unavailable briefly. From `~/pleth`:

```bash
umask 077
mkdir -p backups
sudo docker compose stop
sudo docker compose run --rm --no-deps --user 0 --entrypoint tar app \
  -C /app/data -czf - . > backups/app-data.tar.gz
sudo docker compose run --rm --no-deps --entrypoint tar caddy \
  -C /data -czf - . > backups/caddy-data.tar.gz
sudo docker compose run --rm --no-deps --entrypoint tar caddy \
  -C /config -czf - . > backups/caddy-config.tar.gz
tar -czf backups/config.tar.gz .env Caddyfile docker-compose.yml
sudo docker compose up -d
```

Use dated backup directories to retain older snapshots. Store an encrypted copy off the VM: recordings and the config archive contain private data/secrets; Caddy data contains private TLS keys. A consistent Azure managed-disk snapshot is also possible with both containers stopped.

**Restore on a fresh VM or fresh empty volumes only** (do not overlay an existing live database). Copy the same project/configuration first, restore `.env` securely, build the app, keep services stopped, then:

```bash
sudo docker compose build app
sudo docker compose run --rm --no-deps -T --user 0 --entrypoint tar app \
  -C /app/data -xzf - < backups/app-data.tar.gz
sudo docker compose run --rm --no-deps -T --entrypoint tar caddy \
  -C /data -xzf - < backups/caddy-data.tar.gz
sudo docker compose run --rm --no-deps -T --entrypoint tar caddy \
  -C /config -xzf - < backups/caddy-config.tar.gz
sudo docker compose up -d
```

Preserved app files must belong to UID 10001. If transferring archives through a tool that changes ownership, fix it while the app is stopped with a one-off root container. Preserve old volumes separately before replacing any existing deployment. Never run `docker compose down -v` unless you deliberately intend to erase recordings and certificates.

Monitor the 30 GB disk (`df -h`, `sudo docker system df`, and `sudo docker compose exec app du -sh /app/data`). CSVs, PNGs, backups, Docker images and logs all use space. Keep backups off the VM and review growth regularly. Do not prune volumes containing recordings.

## Update and rotate secrets

Back up first. Copy reviewed source updates using the same exclusions, preserving `.env` and volumes:

```bash
cd ~/pleth
sudo docker compose build app
sudo docker compose up -d --no-deps app
sudo docker compose ps
curl --fail https://pleth.umayanga.dev/healthz
```

Changing `APP_PASSWORD` invalidates previous signed sessions on recreation. Set a new independent `ESP_API_KEY`, update the firmware configuration, then recreate the app; devices using the old key receive 401. Rotate `SESSION_SECRET` to invalidate all sessions too. After editing `.env` use `sudo docker compose up -d --force-recreate --no-deps app`; **restart alone does not reload changed environment variables**. The single-key design has no overlap period, so coordinate ESP key cutover. Keep encrypted backups of the new configuration.

## Verification and project files

```bash
python -m pytest -q
python tools/check_local.py
# Optional browser checks with an already installed /usr/bin/google-chrome:
python -m pip install -r requirements-browser.txt
python tools/check_local.py --browser
```

Checks create a temporary data directory, start/stop only their own loopback server, use fictional CSV/subjects, and delete only those fixtures. Browser screenshots are written into `docs/verification/`. See [verification evidence](docs/verification/README.md) and [Stitch design decisions](docs/design/visual-decisions.md).

- `analyze.py`: shared research module and preserved CLI.
- `app/main.py`, `app/auth.py`, `app/storage.py`: API, bounded requests, auth, SQLite and staged outputs.
- `static/index.html`, `styles.css`, `app.js`, `charts.js`, `vendor/`: local dashboard and pinned Plotly bundle.
- `tests/`: analyzer/API synthetic tests; `tools/check_local.py`: real HTTP/curl and Chrome checks.
- `Dockerfile`, `docker-compose.yml`, `Caddyfile`, `.env.example`, ignore files: deployment package.
- `requirements*.txt`: runtime, test and optional browser dependencies.
- `examples/`: ESP32 upload sketch and root CA bundle.
- `docs/design/`: visual review and a preserved copy of the initial analyzer.

Technical references: [Starlette request streaming](https://starlette.dev/requests/), [Docker's Ubuntu installation guide](https://docs.docker.com/engine/install/ubuntu/), [Caddy TLS chain preferences](https://caddyserver.com/docs/caddyfile/directives/tls), [Let's Encrypt chains](https://letsencrypt.org/certificates/).
