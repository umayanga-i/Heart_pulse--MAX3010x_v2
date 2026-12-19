# Verification evidence — 2026-12-14 (Asia/Colombo)

All recordings and identities used here were synthetic. No recordings, keys or project data were sent to the public domain. Public network inspection was limited to reading its TLS certificate chain. No Azure resources, external deployment or Git commits were created.

## Tests first

`tests/test_analyze.py` and `tests/test_api.py` were written before their corresponding implementations. First collection failed with:

```text
ImportError: cannot import name 'analyze_file' from 'analyze'
ModuleNotFoundError: No module named 'app.main'
2 errors during collection
```

After implementation and additional regression checks:

```text
MPLCONFIGDIR=/tmp/pleth-mpl .venv/bin/python -m pytest -q
27 passed, 1 warning in 6.64s
```

The warning is Starlette's deprecation notice for its httpx-based test client, not a failing application check. Tests run with Python 3.12.16 in the project virtual environment. TestClient needed local socket access outside the network sandbox; the initial sandbox run hung at event-loop startup and was stopped.

Coverage includes exact comparison with the preserved original processing output at 200 Hz; synthetic 72 bpm; all rate precedence rules and bad host timestamps; missing optional columns; few beats; constant/low/saturated signals; cropping; both uploads; separate credentials; login/ESP limits; CSRF; restart persistence; duplicates; metadata; all downloads; deletion; invalid CSV and short/oversized/chunked requests; failed range and injected partial PNG failure preserving prior outputs; exact zoom samples; and concurrent requests proving one active analysis with queue overflow returning 503.

## Real HTTP and browser

```text
MPLCONFIGDIR=/tmp/pleth-mpl .venv/bin/python tools/check_local.py --browser
HTTP PASS: health, browser upload, curl ESP upload, list, metadata/rename, reanalysis, three downloads.
BROWSER PASS: login, multipart upload, desktop/mobile, both themes, drawer, ESP polling, draft preservation, A/B selection race, failed range, invalid CSV error, logout clears chart data, no external requests, no JS errors.
HTTP PASS: deleted only the synthetic fixtures in the temporary data directory.
```

This check started its own loopback uvicorn process on an unused port and terminated it in a `finally` block. The temporary directory contained both SQLite and files. Chrome used an isolated temporary browser context and the installed `/usr/bin/google-chrome`, with project-local Playwright 1.56.0. The downloaded Python runtime was copied into `.venv/runtime` so the prepared environment does not depend on `/tmp` surviving. No browser or system package was installed.

Screenshots reviewed:

- [Desktop light](desktop-light.png)
- [Desktop dark](desktop-dark.png)
- [Mobile light](mobile-light.png)
- [Mobile drawer dark](mobile-drawer-dark.png)

The sidebar auto-refresh was tested with a real synthetic ESP upload, waiting for the next 10-second poll. Unsaved notes remained intact. A delayed recording A request followed immediately by B left B's data and source selected. Browser network monitoring found no third-party requests.

## CLI and packaging

- `node --check static/app.js` and `node --check static/charts.js`: pass.
- Python compilation: pass.
- CLI `--no-show --window 10 --start 5 --end 25`: generated overview plus all three zoom PNGs in a temporary directory.
- Standalone Docker Compose v2.39.4 `config --quiet` with throwaway configuration: pass. Secrets were not printed.
- Caddy v2.10.2 `validate --config Caddyfile --adapter caddyfile`: `Valid configuration`.
- Embedded X1/X2 root certificates match the machine trust-store copies. Public hostname verification explicitly using ISRG Root X2 returned `Verify return code: 0 (ok)`.

The public hostname resolved to 104.21.68.180 and its current pre-deployment certificate issuer was Let's Encrypt YE2, with a verification chain to ISRG Root X2. The sketch therefore embeds both X1 and X2, with a deployment-time verification procedure in the README. This is not evidence that the new app is publicly deployed.

## Not verified here

- Docker image build, container startup and volume backup/restore: Docker Engine is unavailable. Compose/Caddy syntax was validated with project-local standalone binaries only.
- Azure deployment, DNS cutover, NSG rules, automatic certificate issuance/renewal and behavior under the B1ms container memory limit: deployment intentionally remains with the owner.
- ESP32 Arduino compilation and physical sensor/SD/WiFi upload: no Arduino toolchain or hardware was available.
- Interactive desktop CLI window: headless CLI was tested; a Tk/Qt GUI session was not opened.
- Browser coverage used Chrome at desktop and 390px mobile viewport sizes, not physical mobile devices or Safari/Firefox.
