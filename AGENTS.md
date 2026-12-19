# AGENTS.md

Guidance for coding agents (and humans) working on this repository, in
particular **adding support for another Stellantis brand**. Only MyCitroën is
tested today; see *Supported brands* in the README.

## What this service does

`POST /` (the contract the Stellantis Vehicles integration uses) receives the
mobile app's OAuth authorize URL plus the user's email and password. Headless
Chromium opens the URL, fills the Gigya login form, accepts the consent page,
and catches the redirect to the app's custom scheme
(`mymacsdk://oauth2redirect/<culture>?code=…` for Citroën). The `code` goes
back to the integration, which exchanges it for tokens itself.

| File | Role |
|---|---|
| `src/stellantis_login/main.py` | HTTP API, settings, host allowlist (`ALLOWED`), error → status/message mapping |
| `src/stellantis_login/login.py` | Login state machine, selectors (`SEL`), Gigya error codes (`GIGYA_ERRORS`) |
| `src/stellantis_login/redirect.py` | Authorize-URL validation and code extraction (pure functions) |
| `src/stellantis_login/metrics.py` | Prometheus metrics (labels: outcomes and step names only) |
| `src/stellantis_login/probe.py` | Hourly login-page probe without credentials |
| `grafana/` | Grafana dashboard (import JSON) and alert rules (provisioning YAML); keep them in step with `metrics.py` |
| `tests/test_login_flow.py` | Real Chromium against a local mock of the Gigya + consent pages |
| `scripts/probe_login_page.py` | Probe a real login page without a real account |

## Development

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]' && playwright install chromium
pytest                                   # unit, API and mock end-to-end tests
docker build -t stellantis-login .       # or podman build
```

CI (`.github/workflows/ci.yml`) runs the tests, builds amd64 and aarch64
images, smoke-tests them and pushes to GHCR from `main`.

## Adding a brand

What differs per brand is data, not code: the login host, the app's redirect
scheme, and possibly the page markup. The redirect scheme is read from the
authorize URL at request time, so usually only the allowlist, tests and docs
change. Known values (from the integration's
`custom_components/stellantis_vehicles/client/psa/configs.json`):

| Brand | Login host (`oauth_url`) | Redirect scheme | Allowlist suffix |
|---|---|---|---|
| Citroën | `idpcvs.citroen.com` | `mymacsdk` | `citroen.com` (tested) |
| Peugeot | `idpcvs.peugeot.com` | `mymap` | `peugeot.com` |
| DS | `idpcvs.driveds.com` | `mymdssdk` | `driveds.com` |
| Opel | `idpcvs.opel.com` | `mymopsdk` | `opel.com` |
| Vauxhall | `idpcvs.vauxhall.co.uk` | `mymvxsdk` | `vauxhall.co.uk` |

Check these against the integration's current `configs.json` first; they can
change.

### 1. Build an authorize URL

The integration builds it as:

```
{oauth_url}/am/oauth2/authorize?client_id={client_id}&response_type=code
  &redirect_uri={scheme}://oauth2redirect/{culture}&scope=openid%20profile%20email&locale={locale}
```

`client_id` and `locale` come from the brand's per-country entry in
`configs.json`; `culture` is the country code in lower case (e.g. `fr`). The
integration's *manual mode* also shows this link.

### 2. Probe without an account

```sh
python scripts/probe_login_page.py '<authorize URL>'
```

Expect: the login form selectors (`email`, `password`, `submit`) visible, no
`captcha`, and the invisible reCAPTCHA badge present (that's normal). If the
form isn't found, the brand's login page differs: inspect it and add its
selectors to `SEL` **after** the existing ones (Citroën's must keep working).

### 3. Check how a wrong password is rejected

```sh
python scripts/probe_login_page.py '<authorize URL>' --wrong-password
```

This submits a made-up account (`nobody@example.com`) twice. Expect a visible
`.gigya-error-msg-active` element with a `gigya-error-code-403042` class and
`get_code: InvalidCredentials`. A different code or markup means updating
`GIGYA_ERRORS` / `SEL["error"]` and the mock in `tests/test_login_flow.py`.

### 4. One real login, by the account owner

This needs a real account of that brand; an agent must not invent or reuse
credentials. Have the owner run the helper locally (`uvicorn
stellantis_login.main:app --port 8099` with
`ALLOWED_HOST_SUFFIXES=citroen.com,<new suffix>`) and point their integration's
*Login service URL* at it, so they type their own password into Home
Assistant. Read the helper's log: expect `step done: password`, `consent page:
accepting`, `step done: consent`, `login ok`. Then confirm the integration
finished (tokens exchanged, vehicle loaded).

### 5. Make it official

- Add the suffix to the default `ALLOWED` in `main.py`.
- Add a test (at least `test_api.py`: the brand's host is accepted; a mock
  variant in `test_login_flow.py` if its markup differs).
- Update the README *Supported brands* table (and what was verified) and
  `DOCS.md`.

## Rules

- **Never print, log or commit credentials, codes, tokens or the API token.**
  The helper logs outcomes only; keep it that way. Redact when showing logs.
- **Be sparing with live logins.** Each attempt is a real login on the
  brand's servers; repeated failures can lock the account or trigger
  captchas. Use the made-up account for failure paths, and the owner's
  account only for the final success check.
- **Gigya submits the form in the background**: the form stays visible after
  submitting. Act on each step once (see `_drive`); never resubmit.
- **Only visible elements count**: Gigya pages contain many hidden inputs and
  error elements (`_shown` filters on visibility).
- **The reCAPTCHA badge is not a captcha.** Only a challenge frame
  (`recaptcha/api2/bframe`) or a captcha error code is.
- **Network problems look like login problems.** The image is Debian
  (glibc), which tries DNS resolvers one after another: a dead resolver costs
  ~8 s per lookup and logins time out. Geo-aware DNS can also send traffic to
  far-away endpoints (seen: Singapore from France, ~300 ms per round trip).
  Check DNS and latency from inside the container before changing selectors.
- **Stellantis's servers are quite frequently down.** Both the login
  servers (`idpcvs.*`) and the connected-car API (`api.groupe-psa.com`) have
  outages, so when the probe or a login fails, rule them out before touching
  the code. Signature of a login-server outage (seen 2026-12-19):
  - `ERR_CONNECTION_RESET` / `Connection reset by peer` on the authorize path,
    right after the TLS handshake, while `https://idpcvs.citroen.com/` returns
    **503** with `Server: BigIP`;
  - **every brand at once** (`idpcvs.peugeot.com`, `.opel.com`, `.driveds.com`
    too), whatever the user agent, from any network: the MyCitroën app on
    mobile data can't log in either;
  - Home Assistant's token refreshes fail the same way, then the car API
    answers 401 or times out and the car's data goes stale.

  Quick check: `curl -sI https://idpcvs.citroen.com/` (503 during an outage)
  and `curl -s -o /dev/null -w '%{http_code}' '<authorize URL>'` (exit 56,
  connection reset). Nothing to fix on our side: wait. Tell the user **not to
  reconfigure the integration** meanwhile, since a new login fails too; HA keeps
  its refresh token and reconnects by itself unless the outage outlasts it.
- **Metrics labels never carry user data** (emails, codes, tokens, URLs with
  query strings). Add new outcomes to `metrics.RESULTS` so their series exist
  from startup.
- No co-author trailers in commit messages.
