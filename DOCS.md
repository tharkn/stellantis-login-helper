# Stellantis Login Helper

Logs in to your MyCitroën account for the **Stellantis Vehicles**
integration, on your own Home Assistant machine, instead of the integration's
public login server. Other Stellantis brands are untested and disabled by
default. Your password goes from Home Assistant to this app and on to
Stellantis, nowhere else, and is never stored.

## Setup

1. Set an **API token** in this app's Configuration tab (any long random
   string), then start the app. The first start after install can take a few
   minutes on a Raspberry Pi.
2. In Home Assistant: **Settings → Devices & services → Stellantis Vehicles →
   ⋮ → Reconfigure → oauth**, leave *manual mode* off, and set
   **Login service URL** to:

   ```
   http://local-stellantis-login:8099/?token=YOUR_API_TOKEN
   ```

   The integration remembers this URL for future re-logins.

## Options

| Option | Default | |
|---|---|---|
| `api_token` | empty | Required in the URL as `?token=` when set. Recommended. |
| `login_timeout_s` | 90 | Time limit for one login. |
| `debug_screenshots` | off | When a login gets stuck, saves a screenshot and the page text to `/share/stellantis_login_debug/`. The screenshot may show your email (never the password). Turn off after troubleshooting. |

## Errors shown in Home Assistant

| Message | Meaning |
|---|---|
| Email or password rejected | Check your credentials in the official app. |
| Account temporarily locked | Too many failed logins: wait, then check in the official app. |
| Login rejected by the login page | The page showed another error; its message is in brackets. |
| Captcha required: use manual mode | Stellantis asked for a captcha; log in once with manual mode. |
| Unrecognised login page | The login pages changed. Turn on `debug_screenshots` and retry. |
| Login timed out | Stellantis was slow or unreachable; retry. |
| Wrong or missing login service token | The `?token=` in the URL doesn't match the app's `api_token`. |
