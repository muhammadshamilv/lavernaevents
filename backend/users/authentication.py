from fnmatch import fnmatch
from urllib.parse import urlsplit

from django.conf import settings
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

SAFE_METHODS = ("GET", "HEAD", "OPTIONS", "TRACE")


def _origin_of(url: str) -> str:
    parts = urlsplit((url or "").strip())

    if not parts.scheme or not parts.netloc:
        return ""

    return f"{parts.scheme}://{parts.netloc}".lower()


def allowed_origins() -> list[str]:
    """Origins allowed to make cookie-authenticated writes (besides the
    request's own host): CSRF_TRUSTED_ORIGINS, the frontend origin and, in
    development, the CORS origins. Entries may hold a `*` wildcard."""

    origins = [o.strip().lower() for o in settings.CSRF_TRUSTED_ORIGINS if o.strip()]
    frontend = _origin_of(getattr(settings, "FRONTEND_URL", ""))

    if frontend:
        origins.append(frontend)

    if settings.DEBUG:
        origins.extend(o.strip().lower() for o in settings.CORS_ALLOWED_ORIGINS)

    return origins


def request_origin_is_allowed(request) -> bool:
    """True when the Origin (or, failing that, the Referer) of an unsafe
    request is one of ours. A request with neither header is refused: every
    browser sends Origin on cross-origin writes."""

    origin = (request.META.get("HTTP_ORIGIN") or "").strip()

    if origin:
        if origin.lower() == "null":
            return False

        candidate = _origin_of(origin)
    else:
        candidate = _origin_of(request.META.get("HTTP_REFERER") or "")

    if not candidate:
        return False

    own = f"{request.scheme}://{request.get_host()}".lower()

    if candidate == own:
        return True

    return any(
        candidate == allowed or ("*" in allowed and fnmatch(candidate, allowed))
        for allowed in allowed_origins()
    )


class CookieJWTAuthentication(JWTAuthentication):
    """JWT authentication that reads the access token from an httpOnly cookie.

    Falls back to the standard `Authorization: Bearer <token>` header so
    existing tooling (API tests, Postman) keeps working unchanged.

    A stale, expired or malformed cookie, a token for a user that no
    longer exists, and a suspended user are all treated as "not logged
    in" (return None) instead of failing the request. Otherwise one old
    cookie would turn every request, even public AllowAny pages such as
    login, register and the guest response page, into a 401.

    CSRF: a POST/PUT/PATCH/DELETE that is authenticated by the cookie (not
    by a Bearer header, which a browser never attaches by itself) must carry
    an Origin/Referer from `allowed_origins()` or the request's own host,
    else 403. SameSite=Lax stays the first line of defence.
    """

    def authenticate(self, request):
        header = self.get_header(request)

        if header is not None:
            raw_token = self.get_raw_token(header)
            from_cookie = False
        else:
            raw_token = request.COOKIES.get("access_token")
            from_cookie = True

        if raw_token is None:
            return None

        try:
            validated_token = self.get_validated_token(raw_token)
            user = self.get_user(validated_token)
        except (InvalidToken, TokenError, AuthenticationFailed):
            return None

        # Suspending a user takes effect on their very next request, not
        # when the access token finally expires.
        if getattr(user, "is_suspended", False):
            return None

        if (
            from_cookie
            and request.method not in SAFE_METHODS
            and not request_origin_is_allowed(request)
        ):
            raise PermissionDenied("Cross-site request refused.")

        return user, validated_token
