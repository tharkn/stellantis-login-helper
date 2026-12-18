"""Prometheus metrics. Labels only ever hold outcomes and step names, never
emails, codes or tokens."""
from importlib.metadata import PackageNotFoundError, version

from prometheus_client import Counter, Gauge, Histogram

NS = "stellantis_login"

# Every possible outcome, so all series exist (at 0) from startup and
# `increase()` / absence alerts work before the first failure.
RESULTS = ("ok", "invalid_credentials", "captcha", "account_locked", "login_rejected",
           "unexpected_page", "timeout", "bad_request", "unauthorized", "error")
STEPS = ("login_page", "password", "consent", "code")
PROBE_PHASES = ("dns", "connect", "login_page")

LOGIN_BUCKETS = (1, 2, 5, 10, 15, 20, 30, 45, 60, 90, 120)

ATTEMPTS = Counter(f"{NS}_attempts", "Login attempts by outcome.", ["result"])
DURATION = Histogram(f"{NS}_duration_seconds", "Duration of a login attempt.", ["result"],
                     buckets=LOGIN_BUCKETS)
STEP = Histogram(f"{NS}_step_seconds",
                 "Time from the start of a login until each step was reached.", ["step"],
                 buckets=LOGIN_BUCKETS)
IN_PROGRESS = Gauge(f"{NS}_in_progress", "Logins running right now.")
LAST_ATTEMPT = Gauge(f"{NS}_last_attempt_timestamp_seconds", "When the last login attempt ended.")
LAST_SUCCESS = Gauge(f"{NS}_last_success_timestamp_seconds", "When the last login succeeded.")
LAST_OK = Gauge(f"{NS}_last_attempt_success",
                "1 if the last login attempt returned a code, 0 if it failed.")

PROBE_OK = Gauge(f"{NS}_probe_success",
                 "1 if the last probe found the login form, 0 if not. "
                 "The probe loads the login page without credentials.")
PROBE_SECONDS = Gauge(f"{NS}_probe_seconds", "Duration of each phase of the last probe.",
                      ["phase"])
PROBE_LAST = Gauge(f"{NS}_probe_last_run_timestamp_seconds", "When the last probe ran.")
PROBE_FAILURES = Counter(f"{NS}_probe_failures", "Failed probes by reason.", ["reason"])

try:
    _VERSION = version("stellantis-login")
except PackageNotFoundError:
    _VERSION = "unknown"
BUILD = Gauge(f"{NS}_build_info", "Running version.", ["version"])
BUILD.labels(_VERSION).set(1)

for _r in RESULTS:
    ATTEMPTS.labels(_r)
    DURATION.labels(_r)
for _s in STEPS:
    STEP.labels(_s)
for _p in PROBE_PHASES:
    PROBE_SECONDS.labels(_p)
for _reason in ("dns", "connect", "login_page", "error"):
    PROBE_FAILURES.labels(_reason)
PROBE_OK.set(float("nan"))  # unknown until the first probe


def record_attempt(result: str, seconds: float | None, now: float) -> None:
    ATTEMPTS.labels(result).inc()
    if seconds is not None:
        DURATION.labels(result).observe(seconds)
    LAST_ATTEMPT.set(now)
    if result in ("bad_request", "unauthorized"):
        return  # rejected before any login: says nothing about the workflow
    LAST_OK.set(1 if result == "ok" else 0)
    if result == "ok":
        LAST_SUCCESS.set(now)
