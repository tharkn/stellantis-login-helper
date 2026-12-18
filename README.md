# Stellantis Login Helper

A small self-hosted web service that turns a Stellantis (Citroën, Peugeot, DS,
Opel, Vauxhall) mobile-app OAuth login into an authorization `code`, so the
Home Assistant Stellantis Vehicles integration can authenticate without a
third-party server and without DevTools copy-pasting.

Runs as a Home Assistant add-on (or any Docker host). Your password is used
once, in memory, on your own network.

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
| 422 | `{"error": "invalid_credentials"}` | The login page rejected email or password |
| 422 | `{"error": "captcha"}` | A captcha appeared: use interactive login |
| 502 | `{"error": "unexpected_page"}` | A page the state machine doesn't recognise (selectors need updating) |
| 504 | `{"error": "timeout"}` | No code within the time limit |

`GET /health` returns `{"ok": true}`.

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
| `ALLOWED_HOST_SUFFIXES` | `citroen.com,peugeot.com,driveds.com,opel.com,vauxhall.co.uk,stellantis.com,mpsa.com` | Comma-separated |
| `LOGIN_TIMEOUT_S` | `60` | Whole-login time limit |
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

- [ ] **Run a live login.** Login and consent selectors come from the
      working upstream worker (Gigya form, `#cvs_from`); the captcha and
      error-message selectors are still unverified guesses.
- [ ] Interactive fallback for captchas: run headed Chromium under Xvfb and
      stream it through noVNC on the add-on's Ingress page; the user logs in by
      hand, and the same redirect watcher returns the code
      (`POST /v1/interactive` is stubbed, 501).
