# Stellantis Login Helper

A small self-hosted web service that turns a **MyCitroën** mobile-app OAuth
login into an authorization `code`, so the Home Assistant Stellantis Vehicles
integration can authenticate without a third-party server and without
DevTools copy-pasting.

Runs as a Home Assistant add-on (or any Docker host). Your password is used
once, in memory, on your own network.

> **Written by an AI.** This project was designed and written by Claude
> (Anthropic's AI model) in Claude Code, at the request of and under the
> direction of the repository owner, who tested it against their own car and
> Home Assistant setup. Review it as you would any third-party code before
> giving it your credentials.

## Supported brands

| Brand | App | Status |
|---|---|---|
| Citroën | MyCitroën | **Tested**: real logins, wrong-password handling |
| Peugeot | MyPeugeot | ⚠️ Untested |
| DS | MyDS | ⚠️ Untested |
| Opel | MyOpel | ⚠️ Untested |
| Vauxhall | MyVauxhall | ⚠️ Untested |

**The other brands are untested.** They use the same Stellantis login
platform, so the flow may work, but nobody has logged in with them. They are
refused by default (`ALLOWED_HOST_SUFFIXES=citroen.com`); you can add their
login hosts (`peugeot.com`, `driveds.com`, `opel.com`, `vauxhall.co.uk`) at
your own risk. To add a brand properly, follow [AGENTS.md](AGENTS.md).

## How it works

```
HA integration ──POST / {url, email, password}──────────────────▶ helper
                                                                    │
                       headless Chromium (fresh, throwaway context) │
                       authorize_url → login form → consent page    │
                       → 302 Location: mymacsdk://oauth2redirect/…?code=XYZ
                                                                    │
HA integration ◀──────────────── {"code": "XYZ"} ───────────────────┘
```

* **Brand-agnostic.** The caller sends the exact authorize URL it built
  (client id, PKCE, state…). The helper reads `redirect_uri` from it and waits
  for the browser to be redirected there. No per-brand secrets live here.
* **The code is caught from the network, not scraped**: from the `Location`
  header of the final 3xx response, with failed-navigation and frame-navigation
  events as backups (Chromium cannot open custom schemes like `mymacsdk://`).
* **The login is a small state machine**, not a fixed script: on each step it
  looks at the page and does whatever applies (email, password, consent,
  captcha, error). This survives the order of pages changing.

## API

### `POST /` (drop-in for the Stellantis Vehicles integration)

This is the contract the integration uses today (`client/psa/client.py`,
`get_oauth_code`), so no integration change is needed: set its **Login service
URL** to `http://local-stellantis-login:8099/`, or
`http://local-stellantis-login:8099/?token=<API_TOKEN>` if you set a token (the
integration can't send custom headers).

```json
{ "url": "https://idpcvs.citroen.com/am/oauth2/authorize?…", "email": "…", "password": "…" }
```

Success: `200 {"code": "…"}`. Failure: `4xx/5xx {"message": "…", "code": <status>}`,
which the integration shows as `message - status`. `timeout_page`,
`timeout_input` and `debug` are accepted and ignored.

### `POST /v1/code` (richer API)

```json
{ "authorize_url": "https://…/authorize?client_id=…&redirect_uri=mymacsdk%3A%2F%2F…",
  "email": "you@example.com",
  "password": "…" }
```

| Status | Body | Meaning |
|---|---|---|
| 200 | `{"code": "…", "redirect_uri": "…"}` | Success |
| 400 | `{"error": "bad_request"}` | Malformed URL, http(s) redirect, or host not allowed |
| 401 | `{"error": "unauthorized"}` | Missing or wrong `X-Api-Token` (when configured) |
| 422 | `{"error": "invalid_credentials", "detail": "…"}` | The login page rejected email or password (Gigya code 403042) |
| 422 | `{"error": "captcha", "detail": "…"}` | A captcha challenge or a captcha error code (401020, 401021, 400021) |
| 422 | `{"error": "account_locked", "detail": "…"}` | Account temporarily locked (403120) |
| 422 | `{"error": "login_rejected", "detail": "…"}` | Any other error shown by the login page |
| 502 | `{"error": "unexpected_page"}` | A page the state machine doesn't recognise (selectors need updating) |
| 504 | `{"error": "timeout"}` | No code within the time limit |

`detail` is the login page's own message and Gigya error code, e.g.
`Identifiant ou mot de passe invalide [403042]`. On `POST /` it is appended to
`message`.

`GET /health` returns `{"ok": true}`.

## Metrics

`GET /metrics` serves Prometheus metrics (no token: they hold only outcomes,
durations and timestamps, never emails, codes or tokens).

| Metric | Type | Meaning |
|---|---|---|
| `stellantis_login_attempts_total{result}` | counter | Login attempts by outcome: `ok`, `invalid_credentials`, `captcha`, `account_locked`, `login_rejected`, `unexpected_page`, `timeout`, `error`, `bad_request`, `unauthorized` |
| `stellantis_login_duration_seconds{result}` | histogram | Duration of each attempt |
| `stellantis_login_step_seconds{step}` | histogram | Time from the start until `login_page`, `password`, `consent` and `code` were reached |
| `stellantis_login_in_progress` | gauge | Logins running now |
| `stellantis_login_last_attempt_success` | gauge | 1/0 for the last real attempt (`bad_request`/`unauthorized` don't count) |
| `stellantis_login_last_attempt_timestamp_seconds`, `stellantis_login_last_success_timestamp_seconds` | gauge | When the last attempt ended / last succeeded |
| `stellantis_login_probe_success` | gauge | 1 if the last probe found the login form, 0 if not, NaN before the first probe |
| `stellantis_login_probe_seconds{phase}` | gauge | Last probe's `dns`, `connect` and `login_page` durations |
| `stellantis_login_probe_failures_total{reason}` | counter | Failed probes by phase |
| `stellantis_login_probe_last_run_timestamp_seconds` | gauge | When the last probe ran |
| `stellantis_login_build_info{version}` | gauge | Running version |

**The probe.** Real logins are rare (only when Home Assistant must log in
again), so failures alone would show a broken workflow too late. Every
`PROBE_INTERVAL_S` the service loads the MyCitroën login page **without
credentials** and checks that the login form appears. It catches page
changes, DNS trouble, far-away endpoints and a broken browser before a real
login needs them. It is skipped while a real login runs.

**Grafana.** [`grafana/`](grafana/) has a ready-made dashboard and alert rules:

- [`grafana/dashboard.json`](grafana/dashboard.json): *Dashboards → New → Import*, then
  pick the Prometheus-compatible data source that scrapes `/metrics`. Rows:
  health at a glance (probe, page load, last login, version, alert states),
  probe timings and failures, real logins by outcome and time per step.
- [`grafana/alert-rules.yaml`](grafana/alert-rules.yaml): the four rules below
  as a Grafana provisioning file (`critical` only when the probe fails twice
  in a row; the others are `warning`). See the comment at its top for setup.

The same alerts in plain PromQL, for other alerting setups:

```promql
# The login page can't be loaded or has changed (probe runs hourly)
stellantis_login_probe_success == 0
# The probe stopped running (service down, or scraping broken)
time() - stellantis_login_probe_last_run_timestamp_seconds > 3 * 3600
# The last real login failed for a reason other than a wrong password
stellantis_login_last_attempt_success == 0
  and on() increase(stellantis_login_attempts_total{result!~"ok|invalid_credentials|bad_request|unauthorized"}[1d]) > 0
# Login page getting slow (the cause was DNS, twice)
stellantis_login_probe_seconds{phase="login_page"} > 20
```

## Security

* Credentials are never written to disk or logs; each login uses a new
  incognito browser context that is closed afterwards.
* `authorize_url` must point at an allowed Stellantis login host
  (`ALLOWED_HOST_SUFFIXES`), so the service can't be used to post your
  password to arbitrary sites.
* Optional shared secret (`API_TOKEN`) checked against the `X-Api-Token` header.
* One browser at a time (`MAX_CONCURRENT_LOGINS`) to keep memory bounded.
* Bind it to the internal HA network only; it does not need to be exposed.

## Configuration (environment variables / add-on options)

| Variable | Default | |
|---|---|---|
| `API_TOKEN` | empty (no check) | Shared secret for `X-Api-Token` |
| `ALLOWED_HOST_SUFFIXES` | `citroen.com` | Comma-separated login hosts allowed in `url`/`authorize_url`. Other brands are untested, see above. |
| `LOGIN_TIMEOUT_S` | `90` | Whole-login time limit |
| `PROBE_INTERVAL_S` | `3600` | Seconds between login-page probes; `0` disables the probe |
| `PROBE_URL` | MyCitroën (France) authorize URL | Page the probe loads |
| `MAX_CONCURRENT_LOGINS` | `1` | |

## Run

```sh
# local dev
pip install -e '.[dev]' && playwright install chromium
uvicorn stellantis_login.main:app --port 8099
pytest

# docker
docker build -t stellantis-login . && docker run -p 8099:8099 stellantis-login
```

### As a Home Assistant app (add-on)

1. Copy this whole folder to the HA host as `/addons/stellantis_login/`
   (with the *Samba share* app it's the `addons` share; with the *SSH* app,
   `scp -r` it there).
2. **Settings → Apps → App store → ⋮ → Check for updates**; it appears under
   *Local apps*. Install it (Home Assistant builds the image; several minutes
   on a Raspberry Pi), set `api_token`, start it.
3. Point the integration at `http://local-stellantis-login:8099/?token=…`;
   see [DOCS.md](DOCS.md).

## Status / TODO

### Done

- [x] **Live login verified** (MyCitroën, France), both locally and from a
      container on a Nomad host: the Stellantis Vehicles integration accepts
      the code from `POST /`, exchanges it for tokens and loads the vehicle.
- [x] amd64 + aarch64 images built and smoke-tested in CI, published to GHCR.

### Login flow (MyCitroën)

- [x] **Wrong password verified on the real page**: Gigya shows
      `gigya-error-code-403042` ("Identifiant ou mot de passe invalide"); the
      helper returns `invalid_credentials` with that message, without
      resubmitting. Other Gigya codes are mapped (captcha, locked account,
      anything else) and tested against the mock only.
- [ ] **Captcha detection is unverified on the real page**: no captcha has
      been triggered yet. The challenge selector (`recaptcha/api2/bframe`
      iframe) and the captcha error codes come from documentation.
- [ ] **Interactive fallback for captchas:** headed Chromium under Xvfb,
      streamed via noVNC; the user logs in by hand and the same redirect
      watcher returns the code (`POST /v1/interactive` is stubbed, 501).
- Other brands are out of scope for now (see *Supported brands* and
  [AGENTS.md](AGENTS.md)).

### Diagnostics

- [x] **Log when a login starts** and when each step is reached
      (`reached password after 21.3s`).
- [x] **Prometheus metrics** on `/metrics`, with an hourly login-page probe
      that times DNS, connect and page load (see *Metrics*). This replaces
      the planned startup self-check. Both real-world problems so far were
      DNS, not the code:
      - dead resolvers in the host's `resolv.conf`: this image is Debian
        (glibc), which tries resolvers one after another, so each lookup
        waited ~8 s for timeouts and the login hit its time limit;
      - geo-DNS: a resolver located (or seen) abroad sends Citroën/Stellantis
        traffic to their Singapore endpoints (~300 ms per round trip), making
        a login take 40–60 s instead of ~10 s.
- [x] **`LOGIN_TIMEOUT_S` defaults to 90.**

### Integration side

- [ ] **Upstream: surface the helper's error message.** On reconfigure the
      integration aborts with an untranslated reason, so every failure
      (timeout, wrong password, captcha) shows as "Unknown error" in the UI
      and nothing is logged; propose a fix to the Stellantis Vehicles
      integration.

### Packaging and docs

- [ ] **Document running outside the HA Supervisor** (plain Docker, Nomad,
      Kubernetes): HA Container installs can't install apps; include setting
      the container's DNS servers.
- [ ] **Use the prebuilt images in the HA app** (`image:` in `config.yaml`)
      so installs don't build Chromium locally; tag images from releases and
      bump `version` per release.
- [ ] **Make the repo an HA app repository** (`repository.yaml` + app in a
      subfolder) so it can be added by URL in the App store.
- [ ] **Add a license.**
