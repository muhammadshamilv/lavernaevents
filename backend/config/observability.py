"""Error reporting to Sentry, off unless SENTRY_DSN is set, with no personal data.

What is never sent: request bodies, cookies, headers (so no Authorization, no
CSRF token), query strings, the signed-in user, local variables, breadcrumbs,
source-code context lines, the machine name, and any email address, phone number, JWT or "Bearer ..." text inside an error
message. What is sent: the exception type, the (scrubbed) message, the stack
trace with file names and line numbers, the URL path without its query, the
HTTP method, release and environment.

`scrub_event` is the one place that decides this; it is covered by tests.
"""

import re

_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# 10 or more digits, optionally with a leading + and spaces/dashes inside
_PHONE = re.compile(r"(?<![\w.])\+?\d(?:[\s\-]?\d){9,14}(?![\w.])")
_JWT = re.compile(r"eyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]*")
_BEARER = re.compile(r"(?i)\b(bearer|token|authorization)\b[\s:=]+[A-Za-z0-9._\-]{8,}")
_LONG_SECRET = re.compile(r"\b[A-Za-z0-9_\-]{32,}\b")

_DROP_REQUEST_KEYS = ("data", "cookies", "query_string", "headers", "env", "body")


def scrub_text(text):
    if not isinstance(text, str):
        return text

    text = _JWT.sub("[token]", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} [token]", text)
    text = _EMAIL.sub("[email]", text)
    text = _PHONE.sub("[phone]", text)
    return _LONG_SECRET.sub("[redacted]", text)


def scrub_event(event, hint=None):
    request = event.get("request")

    if isinstance(request, dict):
        for key in _DROP_REQUEST_KEYS:
            request.pop(key, None)

        url = request.get("url")

        if isinstance(url, str):
            request["url"] = url.split("?", 1)[0].split("#", 1)[0]

    # Never attach who the user was.
    event.pop("user", None)
    event.pop("breadcrumbs", None)

    for exception in (event.get("exception") or {}).get("values") or []:
        exception["value"] = scrub_text(exception.get("value"))

        for frame in (exception.get("stacktrace") or {}).get("frames") or []:
            frame.pop("vars", None)
            # Source lines are in the repository already; leaving them out
            # also keeps any literal in the code (a test number, a key) out.
            for key in ("pre_context", "context_line", "post_context"):
                frame.pop(key, None)

    logentry = event.get("logentry")

    if isinstance(logentry, dict):
        logentry["message"] = scrub_text(logentry.get("message"))
        logentry.pop("params", None)

    if isinstance(event.get("message"), str):
        event["message"] = scrub_text(event["message"])

    extra = event.get("extra")

    if isinstance(extra, dict):
        event["extra"] = {key: "[removed]" for key in extra}

    return event


def init_sentry(*, dsn, environment="production", release="", traces_sample_rate=0.0, transport=None):
    """Start Sentry. Returns True when started, False when off (no DSN).

    ``transport`` is for tests only."""

    dsn = (dsn or "").strip()

    if not dsn:
        return False

    if not dsn.startswith("https://"):
        raise ValueError("SENTRY_DSN must be an https:// address.")

    import sentry_sdk
    from sentry_sdk.integrations.celery import CeleryIntegration
    from sentry_sdk.integrations.django import DjangoIntegration

    options = dict(
        dsn=dsn,
        environment=environment,
        release=release or None,
        send_default_pii=False,
        include_local_variables=False,
        max_breadcrumbs=0,
        traces_sample_rate=traces_sample_rate,
        server_name="server",
        before_send=scrub_event,
        integrations=[DjangoIntegration(), CeleryIntegration()],
    )

    if transport is not None:
        options["transport"] = transport

    sentry_sdk.init(**options)
    return True
