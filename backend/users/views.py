# backend/users/views.py
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings as jwt_settings
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.tokens import RefreshToken

from .anonymize import AnonymizeError, active_paid_subscription, anonymize_user
from .models import User
from .serializers import (
    ChangePasswordSerializer,
    ForgotPasswordSerializer,
    ResendOTPSerializer,
    ResetPasswordSerializer,
    UpdateProfileSerializer,
    UserLoginSerializer,
    UserRegistrationSerializer,
    UserTokenRefreshSerializer,
    VerifyMobileSerializer,
)
from .services import (
    RESEND_COOLDOWN_SECONDS,
    blacklist_hard,
    OTPThrottled,
    describe_delivery,
    get_user_by_mobile,
    request_password_reset,
    reset_password_with_otp,
    revoke_user_sessions,
    send_verification_otp,
    verify_otp_code,
)


def _user_payload(user: User, request=None) -> dict:
    """The user fields the frontend needs."""

    profile_image = ""

    if user.profile_image:
        try:
            url = user.profile_image.url
            profile_image = request.build_absolute_uri(url) if request else url
        except ValueError:
            profile_image = ""

    return {
        "id": user.id,
        "full_name": user.full_name,
        "email": user.email,
        "mobile_number": user.mobile_number,
        "role": user.role,
        "is_verified": user.is_verified,
        "is_active": user.is_active,
        "profile_image": profile_image,
    }


def _set_auth_cookies(response: Response, access: str, refresh: str) -> None:
    """Attach the access and refresh tokens as httpOnly cookies."""

    access_lifetime = settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"]
    refresh_lifetime = settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"]

    response.set_cookie(
        "access_token",
        access,
        max_age=int(access_lifetime.total_seconds()),
        httponly=True,
        secure=settings.AUTH_COOKIE_SECURE,
        samesite=settings.AUTH_COOKIE_SAMESITE,
        path="/",
    )

    response.set_cookie(
        "refresh_token",
        refresh,
        max_age=int(refresh_lifetime.total_seconds()),
        httponly=True,
        secure=settings.AUTH_COOKIE_SECURE,
        samesite=settings.AUTH_COOKIE_SAMESITE,
        path="/",
    )


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie("access_token", path="/")
    response.delete_cookie("refresh_token", path="/")


def _error(message: str, errors: dict, http_status: int) -> Response:
    return Response(
        {"success": False, "message": message, "errors": errors},
        status=http_status,
    )


class UserRegistrationView(APIView):
    """Register a new LavernaEvents user and send the verification code."""

    permission_classes = [AllowAny]

    def post(self, request):
        serializer = UserRegistrationSerializer(data=request.data)

        if not serializer.is_valid():
            return _error(
                "Registration failed.",
                serializer.errors,
                status.HTTP_400_BAD_REQUEST,
            )

        user = serializer.save()

        otp = send_verification_otp(user)

        return Response(
            {
                "success": True,
                "message": (
                    "User registered successfully. "
                    f"A verification code has been {describe_delivery(otp)}."
                ),
                "data": {
                    **_user_payload(user, request),
                    "cooldown_seconds": RESEND_COOLDOWN_SECONDS,
                },
            },
            status=status.HTTP_201_CREATED,
        )


class UserLoginView(APIView):
    """Authenticate with mobile number and password."""

    permission_classes = [AllowAny]

    def post(self, request):
        serializer = UserLoginSerializer(data=request.data)

        try:
            serializer.is_valid(raise_exception=True)

        except AuthenticationFailed as error:
            # A suspended account gets its own clear message (403);
            # everything else stays a deliberately vague 401.
            if getattr(error.detail, "code", "") == "account_suspended":
                message = str(error.detail)

                return _error(
                    message,
                    {"account": [message]},
                    status.HTTP_403_FORBIDDEN,
                )

            return _error(
                "Invalid mobile number or password.",
                {"authentication": ["Invalid credentials."]},
                status.HTTP_401_UNAUTHORIZED,
            )

        except Exception as error:  # ValidationError for missing fields etc.
            detail = getattr(error, "detail", None)

            if detail is None:
                raise

            return _error(
                "Login failed.",
                detail if isinstance(detail, dict) else {"detail": detail},
                status.HTTP_400_BAD_REQUEST,
            )

        response = Response(
            {
                "success": True,
                "message": "Login successful.",
                # The same user shape as /auth/me/, including profile_image,
                # so the avatar shows straight after login (W7 F7).
                "data": {"user": _user_payload(serializer.user, request)},
            },
            status=status.HTTP_200_OK,
        )

        _set_auth_cookies(
            response,
            access=str(serializer.validated_data["access"]),
            refresh=str(serializer.validated_data["refresh"]),
        )

        return response


class _GraceRefreshToken(RefreshToken):
    """A refresh token whose blacklist check is skipped (signature, expiry and
    type are still verified). Used only to read a just-rotated token."""

    def check_blacklist(self):
        return None


def _recently_rotated(refresh_token: str):
    """The token, when it was blacklisted by a rotation within
    REFRESH_REUSE_GRACE_SECONDS (a second tab that has not seen the new
    cookie yet); otherwise None. Revoked tokens (logout, password change)
    carry an old blacklisted_at and never qualify."""

    try:
        token = _GraceRefreshToken(refresh_token)
    except TokenError:
        return None

    since = timezone.now() - timedelta(seconds=settings.REFRESH_REUSE_GRACE_SECONDS)
    jti = token.payload.get(jwt_settings.JTI_CLAIM)

    if BlacklistedToken.objects.filter(token__jti=jti, blacklisted_at__gte=since).exists():
        return token

    return None


class UserTokenRefreshView(APIView):
    """Issue a new access token and a NEW refresh token (rotation).

    The old refresh token is blacklisted. If it is presented again within
    REFRESH_REUSE_GRACE_SECONDS (two tabs refreshing together) the caller
    gets a fresh access token only, and the refresh cookie the browser
    already holds from the first refresh stays valid.
    """

    permission_classes = [AllowAny]

    def post(self, request):
        refresh_token = request.COOKIES.get("refresh_token")

        if not refresh_token:
            return _error(
                "Token refresh failed.",
                {"refresh": ["No refresh token cookie was found."]},
                status.HTTP_401_UNAUTHORIZED,
            )

        graced = False

        try:
            token = RefreshToken(refresh_token)
        except TokenError:
            token = _recently_rotated(refresh_token)
            graced = token is not None

        user = None

        if token is not None:
            user = User.objects.filter(pk=token[jwt_settings.USER_ID_CLAIM]).first()

        # A suspended or deactivated user must not be able to keep
        # refreshing their way back in.
        if user is None or not user.is_active or user.is_suspended:
            response = _error(
                "Token refresh failed.",
                {"refresh": ["Session is no longer valid."]},
                status.HTTP_401_UNAUTHORIZED,
            )
            _clear_auth_cookies(response)

            return response

        response = Response(
            {
                "success": True,
                "message": "Access token refreshed successfully.",
                "data": {},
            },
            status=status.HTTP_200_OK,
        )

        if graced:
            access = str(token.access_token)
            new_refresh = None
        else:
            serializer = UserTokenRefreshSerializer(data={"refresh": refresh_token})

            if not serializer.is_valid():
                failed = _error(
                    "Token refresh failed.",
                    serializer.errors,
                    status.HTTP_401_UNAUTHORIZED,
                )
                _clear_auth_cookies(failed)

                return failed

            access = str(serializer.validated_data["access"])
            new_refresh = str(serializer.validated_data["refresh"])

        access_lifetime = settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"]

        response.set_cookie(
            "access_token",
            access,
            max_age=int(access_lifetime.total_seconds()),
            httponly=True,
            secure=settings.AUTH_COOKIE_SECURE,
            samesite=settings.AUTH_COOKIE_SAMESITE,
            path="/",
        )

        if new_refresh:
            response.set_cookie(
                "refresh_token",
                new_refresh,
                max_age=int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds()),
                httponly=True,
                secure=settings.AUTH_COOKIE_SECURE,
                samesite=settings.AUTH_COOKIE_SAMESITE,
                path="/",
            )

        return response


class UserLogoutView(APIView):
    """Logout by blacklisting the refresh token."""

    permission_classes = [AllowAny]

    def post(self, request):
        refresh_token = request.COOKIES.get("refresh_token")

        if refresh_token:
            try:
                entry, _ = RefreshToken(refresh_token).blacklist()
                blacklist_hard(entry.token)
            except TokenError:
                pass

        response = Response(
            {"success": True, "message": "Logout successful.", "data": {}},
            status=status.HTTP_200_OK,
        )

        _clear_auth_cookies(response)

        return response


class ForgotPasswordView(APIView):
    """Send a password-reset code to the account's email and mobile.

    The answer is always the same, whether or not the account exists, so
    nobody can use this form to find out who is registered.
    """

    permission_classes = [AllowAny]

    def post(self, request):
        serializer = ForgotPasswordSerializer(data=request.data)

        if not serializer.is_valid():
            return _error(
                "Invalid request.",
                serializer.errors,
                status.HTTP_400_BAD_REQUEST,
            )

        request_password_reset(serializer.validated_data["identifier"])

        return Response(
            {
                "success": True,
                "message": (
                    "If an account exists for that email or mobile number, "
                    "a 6-digit reset code has been sent."
                ),
                "data": {"cooldown_seconds": RESEND_COOLDOWN_SECONDS},
            },
            status=status.HTTP_200_OK,
        )


class ResetPasswordView(APIView):
    """Set a new password using the 6-digit code."""

    permission_classes = [AllowAny]

    def post(self, request):
        serializer = ResetPasswordSerializer(data=request.data)

        if not serializer.is_valid():
            return _error(
                "Password reset failed.",
                serializer.errors,
                status.HTTP_400_BAD_REQUEST,
            )

        success, message = reset_password_with_otp(
            identifier=serializer.validated_data["identifier"],
            code=serializer.validated_data["code"],
            new_password=serializer.validated_data["new_password"],
        )

        if not success:
            return _error(
                message,
                {"code": [message]},
                status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {"success": True, "message": message, "data": {}},
            status=status.HTTP_200_OK,
        )


class VerifyMobileView(APIView):
    """Confirm a mobile number using the registration code."""

    permission_classes = [AllowAny]

    def post(self, request):
        serializer = VerifyMobileSerializer(data=request.data)

        if not serializer.is_valid():
            return _error(
                "Invalid request.",
                serializer.errors,
                status.HTTP_400_BAD_REQUEST,
            )

        success, message = verify_otp_code(
            mobile_number=serializer.validated_data["mobile_number"],
            code=serializer.validated_data["code"],
        )

        if not success:
            return _error(
                message,
                {"code": [message]},
                status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {"success": True, "message": message, "data": {}},
            status=status.HTTP_200_OK,
        )


class ResendOTPView(APIView):
    """Send a fresh registration code (same answer for every number)."""

    permission_classes = [AllowAny]

    def post(self, request):
        serializer = ResendOTPSerializer(data=request.data)

        if not serializer.is_valid():
            return _error(
                "Invalid request.",
                serializer.errors,
                status.HTTP_400_BAD_REQUEST,
            )

        user = get_user_by_mobile(serializer.validated_data["mobile_number"])

        if user is not None and not user.is_verified:
            try:
                send_verification_otp(user)
            except OTPThrottled:
                pass

        return Response(
            {
                "success": True,
                "message": (
                    "If an unverified account with that mobile number exists, "
                    "a new verification code has been sent."
                ),
                "data": {"cooldown_seconds": RESEND_COOLDOWN_SECONDS},
            },
            status=status.HTTP_200_OK,
        )


class UserMeView(APIView):
    """The logged-in user's profile: read it (GET) or update it (PATCH)."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(
            {
                "success": True,
                "message": "Current user retrieved successfully.",
                "data": _user_payload(request.user, request),
            },
            status=status.HTTP_200_OK,
        )

    def patch(self, request):
        serializer = UpdateProfileSerializer(data=request.data)

        if not serializer.is_valid():
            return _error(
                "Profile update failed.",
                serializer.errors,
                status.HTTP_400_BAD_REQUEST,
            )

        user = request.user
        changed = []

        for field in ("full_name", "profile_image"):
            if field in serializer.validated_data:
                setattr(user, field, serializer.validated_data[field])
                changed.append(field)

        if changed:
            user.save(update_fields=[*changed, "updated_at"])

        return Response(
            {
                "success": True,
                "message": "Profile updated successfully.",
                "data": _user_payload(user, request),
            },
            status=status.HTTP_200_OK,
        )


class ChangePasswordView(APIView):
    """A logged-in user changes their password. Every other login ends;
    this browser stays logged in with fresh tokens."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = ChangePasswordSerializer(
            data=request.data,
            context={"request": request},
        )

        if not serializer.is_valid():
            return _error(
                "Password change failed.",
                serializer.errors,
                status.HTTP_400_BAD_REQUEST,
            )

        user = request.user
        user.set_password(serializer.validated_data["new_password"])
        user.save(update_fields=["password", "updated_at"])

        revoke_user_sessions(user)

        refresh = RefreshToken.for_user(user)

        response = Response(
            {"success": True, "message": "Password changed successfully.", "data": {}},
            status=status.HTTP_200_OK,
        )

        _set_auth_cookies(
            response,
            access=str(refresh.access_token),
            refresh=str(refresh),
        )

        return response


class DeleteAccountView(APIView):
    """Self-service erasure of the logged-in account (see users/anonymize.py).

    Needs the current password and `confirm: true`. If an active paid plan
    exists the first call answers 409 with the plan details; the same call
    with `acknowledge_paid_subscription: true` goes ahead. No refund is made.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        data = request.data

        if user.role == User.Role.ADMIN:
            return _error("Admin accounts cannot be erased here.", {"detail": ["Not allowed."]}, status.HTTP_403_FORBIDDEN)

        if data.get("confirm") is not True:
            return _error("Please confirm.", {"confirm": ["Confirmation is required."]}, status.HTTP_400_BAD_REQUEST)

        if not user.check_password(str(data.get("password") or "")):
            return _error("Wrong password.", {"password": ["The password is not correct."]}, status.HTTP_400_BAD_REQUEST)

        acknowledged = data.get("acknowledge_paid_subscription") is True
        paid = active_paid_subscription(user)

        if paid is not None and not acknowledged:
            return _error(
                "You have an active paid plan.",
                {
                    "paid_subscription": [
                        f"{paid.plan.name} is active until {paid.expires_at:%d %b %Y}. "
                        "Deleting your account ends it and no refund is made."
                    ],
                },
                status.HTTP_409_CONFLICT,
            )

        try:
            anonymize_user(user, acknowledge_paid_subscription=acknowledged)
        except AnonymizeError as exc:
            code = status.HTTP_409_CONFLICT if exc.code == "paid_subscription_active" else status.HTTP_403_FORBIDDEN
            return _error(exc.message, {exc.code: [exc.message]}, code)

        response = Response(
            {"success": True, "message": "Your account has been deleted.", "data": {}},
            status=status.HTTP_200_OK,
        )
        _clear_auth_cookies(response)

        return response
