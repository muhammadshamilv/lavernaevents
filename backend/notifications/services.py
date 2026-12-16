import logging
import re
import time
from datetime import timedelta
from email.utils import formataddr, parseaddr

from common.phone import stored_number_to_digits
from decouple import config
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.utils.html import escape
from django.db.models import Q
from django.utils import timezone
from guests.models import Guest
from invitations.models import ActiveFilledTemplate, Invitation, InvitationSend
from invitations.services import (
    InvitationError,
    card_filename,
    format_event_time,
    generate_response_token,
    get_active_filled_template,
    render_active_template_for_guest,
    render_active_template_image,
)
from memberships.services import release_send_quota, reserve_send_quota
from memberships.utils import LimitExceededError

from . import fast2sms
from .send_lock import RECENTLY_SENT_MESSAGE, guest_channel_lock, recently_sent
from .dlt import dlt_alphanumeric, dlt_time, join_variable_values
from .models import NotificationLog


logger = logging.getLogger(__name__)


class NotificationError(Exception):
    """Raised when a notification send action cannot be completed."""

    def __init__(self, message: str, code: str = "notification_error"):
        self.message = message
        self.code = code
        super().__init__(message)


# Errors that mean "no further guest in this batch can succeed either" -
# a bulk send stops at the first one of these instead of failing every
# remaining guest one by one.
BULK_STOP_CODES = {
    "no_active_plan",
    "invitation_limit_exceeded",
    "voice_call_limit_exceeded",
    "voice_call_not_available",
    "platform_pool_exhausted",
    "no_active_template",
    "active_template_wrong_event",
    "voice_unavailable",
    "sms_not_configured",
    "event_not_active",
    "event_date_passed",
}


VOICE_UNAVAILABLE_MESSAGE = (
    "Voice call invitations are not available. Please send by SMS, WhatsApp or Email instead."
)


def voice_unavailable_error() -> "NotificationError":
    """Voice calls are switched off: Fast2SMS (the only messaging provider)
    can play one pre-approved recording but cannot speak a guest's own
    invitation. Plan/top-up voice quota data is kept as it is."""

    return NotificationError(VOICE_UNAVAILABLE_MESSAGE, code="voice_unavailable")


GUEST_OPTED_OUT_MESSAGE = "This guest asked not to be contacted again, so nothing was sent."

# Per-guest errors a bulk run reports as "skipped" (nothing was attempted
# for that guest), with the short reason shown in the results list.
BULK_SKIP_MESSAGES = {
    "missing_email": "No email address.",
    "send_in_progress": "Already being sent by another send.",
    "recently_sent": "Sent a moment ago.",
    "guest_opted_out": "Asked not to be contacted.",
}


# ---------------------------------------------------------------------
# Links and message text
# ---------------------------------------------------------------------

def build_response_link(response_token: str, query_style: bool = False) -> str:
    """Build the guest-facing secure response link for Accept/Reject/Maybe.

    The normal link is <base>/<token> (WhatsApp, email). SMS uses the query
    style <base>?t=<token>, because that is the shape registered for the
    DLT CTA whitelist (https://<domain>/respond?). The page accepts both,
    so links that were already sent keep working.
    """

    frontend_url = (
        getattr(settings, "FRONTEND_GUEST_RESPONSE_URL", "") or "http://localhost:5173/respond"
    ).rstrip("/")

    if query_style:
        return f"{frontend_url}?t={response_token}"

    return f"{frontend_url}/{response_token}"


def build_share_link(invitation: Invitation) -> str:
    """Backend link used in WhatsApp messages. Opening it forwards the guest
    to the normal invitation page, but its HTML carries the card image as
    the link preview (Open Graph), so WhatsApp shows the card above the
    message. Returns "" (callers fall back to the plain page link) when
    there is no card image or no PUBLIC_BACKEND_URL.
    """

    if not invitation.image_file:
        return ""

    public_backend_url = config("PUBLIC_BACKEND_URL", default="").rstrip("/")

    if not public_backend_url:
        return ""

    return f"{public_backend_url}/api/respond/{invitation.response_token}/share/"


def build_calendar_link(invitation: Invitation) -> str:
    """Build the guest-facing .ics download link (kept for compatibility;
    the invitation page now carries its own Add to Calendar buttons)."""

    public_backend_url = config(
        "PUBLIC_BACKEND_URL",
        default="http://localhost:8000",
    ).rstrip("/")

    return f"{public_backend_url}/api/respond/{invitation.response_token}/calendar/"


def build_invitation_image_link(invitation: Invitation) -> str:
    """Public link to the rendered invitation card image, or "" if there
    is no image or no PUBLIC_BACKEND_URL to build a reachable link from.

    WhatsApp (wa.me) and SMS can't carry an attachment, so for those
    channels the card is shared as a link instead. Email attaches the
    image directly and does not use this.

    With cloud storage (Supabase / S3) the file URL is already an absolute
    public https:// address and is returned as is; with local storage it
    is a relative /media/... path that gets PUBLIC_BACKEND_URL put in front.
    """

    if not invitation.image_file:
        return ""

    image_url = invitation.image_file.url

    if image_url.startswith("http://") or image_url.startswith("https://"):
        return image_url

    public_backend_url = config("PUBLIC_BACKEND_URL", default="").rstrip("/")

    if not public_backend_url:
        return ""

    return f"{public_backend_url}{image_url}"


def build_invitation_text(
    invitation: Invitation,
    response_link: str,
    channel: str = "",
    is_reminder: bool = False,
) -> str:
    """Letter-style invitation text used for WhatsApp (and as the plain-text
    part of the email). It mirrors the email: greeting, a short warm
    letter, the key details and ONE link to the invitation page that holds
    the card, the Yes / Maybe / No buttons, the location and Add to Calendar.

    For WhatsApp the link passed in is the "share" link (see
    build_share_link), whose page carries the card as its preview image, so
    WhatsApp shows the card on top of this text.
    """

    event = invitation.event
    guest = invitation.guest

    host = event.host_name or getattr(event.organizer, "full_name", "") or ""
    custom = (invitation.rendered_text or "").strip()

    heading = (
        "\u23F0 *Friendly reminder - you are invited!*"
        if is_reminder
        else "\U0001F48C *You are invited!*"
    )

    divider = "\u2501" * 12

    lines = []

    lines += [heading, divider, "", f"Hi *{guest.name}*,", ""]

    if custom:
        lines += [custom, ""]
    else:
        who = f"*{host}* has" if host else "You have been"
        lines += [
            f"{who} invited you to *{event.name}*. "
            "It would make the occasion truly special to have you with us.",
            "",
            f"\U0001F4C5 *Date:* {event.event_date.strftime('%A, %d %B %Y')}",
            f"\u23F0 *Time:* {format_event_time(event)}",
        ]

        if event.venue_name:
            lines.append(f"\U0001F4CD *Venue:* {event.venue_name}")

        lines.append("")

    lines += [
        divider,
        "\U0001F3B4 *Open your invitation card, RSVP & location:*",
        response_link,
        "",
        "Warm regards,",
        f"*{host or 'LavernaEvents'}*",
    ]

    return "\n".join(lines)


def build_sms_text(invitation: Invitation, response_link: str, is_reminder: bool = False) -> str:
    """Short SMS body that always keeps the invitation link intact."""

    event = invitation.event
    guest = invitation.guest

    suffix = f" View your invitation: {response_link}"
    prefix = (
        f"{'Reminder: ' if is_reminder else ''}Hi {guest.name}, you're invited to {event.name} "
        f"on {event.event_date.strftime('%d %b %Y')}."
    )

    max_prefix = 320 - len(suffix)

    if len(prefix) > max_prefix:
        prefix = prefix[: max_prefix - 3].rstrip() + "..."

    return prefix + suffix


def normalize_phone_digits(mobile_number: str) -> str:
    """A guest's stored number as digits WITH the country code, e.g.
    "9188560170" -> "919188560170" and "447911123456" -> "447911123456".

    Delegates to the shared helper in common/phone.py so every app treats
    numbers the same way.
    """

    return stored_number_to_digits(mobile_number)


def build_wa_link(invitation, message: str) -> str:
    """Build a wa.me deep link (no WhatsApp Business API needed)."""

    from urllib.parse import quote

    mobile_number = normalize_phone_digits(invitation.guest.mobile_number)

    return f"https://wa.me/{mobile_number}?text={quote(message)}"


def _build_message_for_channel(invitation: Invitation, channel: str, is_reminder: bool = False) -> str:
    """Build the right message text for the channel being used."""

    response_link = build_response_link(invitation.response_token)

    if channel == NotificationLog.Channel.SMS:
        return build_sms_text(
            invitation,
            build_response_link(invitation.response_token, query_style=True),
            is_reminder,
        )

    if channel == NotificationLog.Channel.WHATSAPP:
        # The share link shows the invitation card as a picture preview in
        # WhatsApp and then opens the normal invitation page.
        response_link = build_share_link(invitation) or response_link

    return build_invitation_text(invitation, response_link, channel, is_reminder)


# ---------------------------------------------------------------------
# Email identity
# ---------------------------------------------------------------------

def _clean_header_text(value: str) -> str:
    """Strip control characters (incl. newlines) so user-supplied text can
    never inject extra email headers."""

    return re.sub(r"[\x00-\x1f\x7f]+", " ", value or "").strip()


def build_email_identity(organizer) -> tuple[str, list[str]]:
    """Return (from_email, reply_to) for an invitation email.

    The message is sent from the platform's own address (so it passes
    SPF/DKIM and isn't spoofing the organizer's mailbox), shown to the
    guest as "<Organizer name> via LavernaEvents", with Reply-To set to
    the organizer's email so a guest's reply lands in their inbox.
    """

    default_from = getattr(settings, "DEFAULT_FROM_EMAIL", "") or ""
    _name, address = parseaddr(default_from)

    if not address:
        address = "no-reply@localhost"

    organizer_name = _clean_header_text(getattr(organizer, "full_name", ""))
    display_name = f"{organizer_name} via LavernaEvents" if organizer_name else "LavernaEvents"

    reply_to_email = _clean_header_text(getattr(organizer, "email", ""))
    reply_to = [reply_to_email] if reply_to_email and "@" in reply_to_email else []

    return formataddr((display_name, address)), reply_to


# ---------------------------------------------------------------------
# Channel handlers - every handler takes (invitation, message, organizer)
# ---------------------------------------------------------------------

def _send_via_whatsapp(invitation, message: str, organizer=None, is_reminder: bool = False) -> NotificationLog:
    """Build a wa.me deep link and log it as LINK_GENERATED (retry path only)."""

    wa_link = build_wa_link(invitation, message)

    return NotificationLog.objects.create(
        invitation=invitation,
        guest=invitation.guest,
        channel=NotificationLog.Channel.WHATSAPP,
        wa_link=wa_link,
        status=NotificationLog.Status.LINK_GENERATED,
    )


def _send_via_whatsapp_one_click(invitation, message: str, organizer=None, is_reminder: bool = False) -> NotificationLog:
    """Build the wa.me link and immediately record the send as SENT.

    wa.me opens WhatsApp on the organizer's own device with the message
    pre-filled; the organizer taps send there. The app cannot see whether
    that final tap happens, so the send is recorded when the link is
    generated and "Resend" is always available.
    """

    wa_link = build_wa_link(invitation, message)

    return NotificationLog.objects.create(
        invitation=invitation,
        guest=invitation.guest,
        channel=NotificationLog.Channel.WHATSAPP,
        wa_link=wa_link,
        status=NotificationLog.Status.SENT,
    )


def build_invitation_html(invitation: Invitation, response_link: str, image_link: str) -> str:
    """HTML invitation email laid out like the WhatsApp message: a warm
    letter, the invitation card, the key details and ONE button."""

    event = invitation.event
    guest = invitation.guest
    link = escape(response_link)

    host = event.host_name or getattr(event.organizer, "full_name", "") or ""
    letter_source = (invitation.rendered_text or "").strip()

    if letter_source:
        paragraphs = [p.strip() for p in letter_source.split("\n\n") if p.strip()]
        letter = "".join(
            f'<p style="margin:0 0 14px;color:#334155;font-size:15px;line-height:1.7">'
            f'{escape(p).replace(chr(10), "<br>")}</p>'
            for p in paragraphs
        )
        details_block = ""
    else:
        who = f"<b>{escape(host)}</b> has" if host else "You have been"
        letter = (
            f'<p style="margin:0 0 14px;color:#334155;font-size:16px;line-height:1.7">'
            f"Dear {escape(guest.name)},</p>"
            f'<p style="margin:0 0 14px;color:#334155;font-size:15px;line-height:1.7">'
            f"{who} invited you to <b>{escape(event.name)}</b>. "
            f"It would make the occasion truly special to have you with us. "
            f"Your personal invitation card is below.</p>"
        )
        details = [
            ("Date", event.event_date.strftime("%A, %d %B %Y")),
            ("Time", format_event_time(event)),
            ("Venue", event.venue_name or ""),
        ]
        rows = "".join(
            f'<tr><td style="padding:7px 0;color:#94a3b8;font-size:11px;letter-spacing:1.5px;'
            f'text-transform:uppercase;width:80px;vertical-align:top">{escape(label)}</td>'
            f'<td style="padding:7px 0;color:#1f2a44;font-size:15px;font-weight:600">{escape(value)}</td></tr>'
            for label, value in details
            if value
        )
        details_block = (
            '<tr><td style="padding:4px 28px 0"><table role="presentation" width="100%" '
            'cellpadding="0" cellspacing="0" style="background:#fdf2f8;border-radius:12px;padding:8px 16px">'
            f"{rows}</table></td></tr>"
        )

    card = (
        f'<tr><td style="padding:6px 20px 14px"><a href="{link}">'
        f'<img src="{escape(image_link)}" alt="Your invitation card" width="560" '
        f'style="display:block;width:100%;max-width:560px;height:auto;border-radius:14px;border:0"></a></td></tr>'
        if image_link
        else ""
    )

    return f"""<!doctype html>
<html><body style="margin:0;padding:0;background:#f4f1f8;font-family:Georgia,'Times New Roman',serif">
<div style="display:none;max-height:0;overflow:hidden;opacity:0">{escape(guest.name)}, you are invited to {escape(event.name)}. Open your invitation.</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f1f8;padding:24px 12px">
<tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:#ffffff;border-radius:18px;overflow:hidden">
<tr><td style="background:#C2185B;padding:26px 24px;text-align:center">
<p style="margin:0;color:#fbcfe8;font-family:Arial,sans-serif;font-size:11px;letter-spacing:4px;text-transform:uppercase">You are invited</p>
<h1 style="margin:10px 0 0;color:#ffffff;font-size:27px;line-height:1.25;font-weight:normal">{escape(event.name)}</h1>
</td></tr>
<tr><td style="padding:26px 28px 8px">
<p style="margin:0 0 14px;color:#1f2a44;font-size:18px">Hi {escape(guest.name)},</p>
{letter}
</td></tr>
{card}
{details_block}
<tr><td align="center" style="padding:26px 24px 10px">
<a href="{link}" style="display:inline-block;background:#C2185B;color:#ffffff;text-decoration:none;font-family:Arial,sans-serif;font-weight:bold;font-size:16px;padding:15px 36px;border-radius:12px">View your invitation</a>
<p style="margin:14px 0 0;color:#94a3b8;font-family:Arial,sans-serif;font-size:12px">Let us know if you can come, see the location and add it to your calendar.</p>
</td></tr>
<tr><td style="padding:10px 24px 24px;text-align:center;color:#94a3b8;font-family:Arial,sans-serif;font-size:11px">
Button not working? Open this link:<br><a href="{link}" style="color:#64748b;word-break:break-all">{link}</a>
</td></tr>
</table>
<p style="color:#94a3b8;font-family:Arial,sans-serif;font-size:11px;margin:14px 0 0">Sent with LavernaEvents</p>
</td></tr></table></body></html>"""


def _send_via_email(invitation, message: str, organizer=None, is_reminder: bool = False) -> NotificationLog:
    """Send the invitation by email from the platform address, shown as
    "<Organizer> via LavernaEvents", with Reply-To set to the organizer.

    The email is HTML (card image + one "View your invitation" button)
    with the plain-text message as the fallback version, and the card is
    also attached so the guest can save it."""

    guest = invitation.guest

    if not guest.email:
        raise NotificationError(
            "This guest has no email address on file.",
            code="missing_email",
        )

    log = NotificationLog.objects.create(
        invitation=invitation,
        guest=guest,
        channel=NotificationLog.Channel.EMAIL,
        status=NotificationLog.Status.LINK_GENERATED,
    )

    from_email, reply_to = build_email_identity(organizer or invitation.event.organizer)

    try:
        response_link = build_response_link(invitation.response_token)
        image_link = build_invitation_image_link(invitation)

        email = EmailMultiAlternatives(
            subject=_clean_header_text(
                f"{'Reminder: ' if is_reminder else ''}You're invited to {invitation.event.name}!"
            ),
            body=message,
            from_email=from_email,
            to=[guest.email],
            reply_to=reply_to or None,
        )

        email.attach_alternative(
            build_invitation_html(invitation, response_link, image_link),
            "text/html",
        )

        if invitation.image_file:
            # Read through Django's storage layer so this works for local
            # disk AND cloud storage (cloud files have no filesystem path).
            attachment_name = invitation.image_file.name.rsplit("/", 1)[-1]

            with invitation.image_file.open("rb") as image_handle:
                email.attach(attachment_name, image_handle.read(), "image/jpeg")

        email.send(fail_silently=False)

    except Exception as exc:
        # Ids and the error type only: provider messages often repeat the
        # address (F12). The full text stays on the organizer's own log row.
        logger.error(
            "Invitation email failed (guest=%s, invitation=%s): %s",
            guest.pk, invitation.pk, exc.__class__.__name__,
        )

        log.status = NotificationLog.Status.FAILED
        log.failure_reason = str(exc)[:255]
        log.save(update_fields=["status", "failure_reason", "updated_at"])

        raise NotificationError(
            "Failed to send email. Please try again.",
            code="email_send_failed",
        )

    log.status = NotificationLog.Status.SENT
    log.save(update_fields=["status", "updated_at"])

    return log


def _fast2sms_failure(response_json: dict, http_status: int) -> tuple[str, str]:
    """(organizer message, log text) for a failed Fast2SMS response."""

    detail = fast2sms.response_detail(response_json, http_status)
    code = response_json.get("status_code", http_status)

    logger.error("Fast2SMS failed: code=%s message=%s", code, detail[:200])

    lowered = detail.lower()

    if "balance" in lowered or "insufficient" in lowered or code in (416, 999):
        shown = "SMS failed: the Fast2SMS wallet has no balance. Please recharge it."
    elif "invalid authentication" in lowered or code == 412:
        shown = "SMS failed: the Fast2SMS API key is wrong."
    elif "template" in lowered or "sender" in lowered or "message id" in lowered or code in (424, 425):
        shown = f"SMS failed: Fast2SMS rejected the sender ID / template ({detail[:120]})."
    else:
        shown = f"SMS failed (Fast2SMS code {code}): {detail[:140]}"

    return shown, f"{code} {detail}"[:255]


def _fast2sms_route() -> str:
    """"dlt" always in production. The free-text "q" route (no DLT, for
    local testing only) is honoured only when DEBUG is on."""

    route = (config("FAST2SMS_ROUTE", default="dlt") or "dlt").strip().lower()

    return "q" if route == "q" and settings.DEBUG else "dlt"


def _mark_failed(log, reason: str) -> None:
    log.status = NotificationLog.Status.FAILED
    log.failure_reason = reason[:255]
    log.save(update_fields=["status", "failure_reason", "updated_at"])


def _send_via_fast2sms(invitation, log, guest, is_reminder: bool = False) -> NotificationLog:
    """Send the SMS through Fast2SMS's DLT route (Indian numbers only).

    Sender FAST2SMS_SENDER_ID and the Message ID FAST2SMS_TEMPLATE_ID (from
    Fast2SMS's DLT Manager); the template variables are filled from
    FAST2SMS_VARIABLES (default "name,event,date,link", in template order).
    Reminders use FAST2SMS_REMINDER_TEMPLATE_ID / FAST2SMS_REMINDER_VARIABLES
    when those are set, and otherwise the invitation template.
    Names go into {#alphanumeric#} slots, so they are cleaned and cut to
    40 characters first; the link is the query style registered with DLT.
    FAST2SMS_ROUTE=q (free text, no DLT) works only with DEBUG on.
    """

    api_key = (config("FAST2SMS_API_KEY", default="") or "").strip()
    route = _fast2sms_route()
    sender_id = (config("FAST2SMS_SENDER_ID", default="") or "").strip()
    template_id = (config("FAST2SMS_TEMPLATE_ID", default="") or "").strip()
    variable_names = config("FAST2SMS_VARIABLES", default="") or "name,event,date,link"

    if is_reminder:
        template_id = (config("FAST2SMS_REMINDER_TEMPLATE_ID", default="") or "").strip() or template_id
        variable_names = config("FAST2SMS_REMINDER_VARIABLES", default="") or variable_names

    if not api_key or (route == "dlt" and not (sender_id and template_id)):
        _mark_failed(log, "Fast2SMS is not configured (API key, sender id or template id missing).")

        raise NotificationError(
            "SMS isn't set up yet. Please contact support.",
            code="sms_not_configured",
        )

    event = invitation.event
    response_link = build_response_link(invitation.response_token, query_style=True)

    # Fast2SMS only delivers to Indian numbers and wants the 10-digit
    # national number, no country code.
    number = fast2sms.indian_national_number(digits=normalize_phone_digits(invitation.guest.mobile_number))

    if number is None:
        _mark_failed(log, "Fast2SMS can only send to Indian numbers.")

        raise NotificationError(
            "This guest's number is not an Indian mobile number, so it can't be reached by SMS. "
            "Try WhatsApp or Email instead.",
            code="sms_international_unsupported",
        )

    if route == "dlt":
        values = {
            "name": dlt_alphanumeric(guest.name, fallback="Guest"),
            "event": dlt_alphanumeric(event.name, fallback="our event"),
            "date": event.event_date.strftime("%d %b %Y"),
            "time": dlt_time(event.event_time, getattr(event, "event_end_time", None)),
            "venue": dlt_alphanumeric(event.venue_name or ""),
            "link": response_link,
        }
        order = [v.strip() for v in variable_names.split(",") if v.strip()]

        payload = fast2sms.dlt_payload(
            sender_id=sender_id,
            message_id=template_id,
            values=join_variable_values(values.get(k, "") for k in order),
            number=number,
        )
    else:
        payload = {
            "route": "q",
            "message": build_sms_text(invitation, response_link, is_reminder),
            "numbers": number,
        }

    ok, data, http_status = fast2sms.post_bulk_v2(api_key, payload)

    if not ok:
        shown, reason = _fast2sms_failure(data, http_status)
        _mark_failed(log, reason)

        raise NotificationError(shown, code="sms_send_failed")

    log.status = NotificationLog.Status.SENT
    log.save(update_fields=["status", "updated_at"])

    return log


def _send_via_sms(invitation, message: str, organizer=None, is_reminder: bool = False) -> NotificationLog:
    """Send the invitation by SMS through Fast2SMS (India, DLT route)."""

    guest = invitation.guest

    log = NotificationLog.objects.create(
        invitation=invitation,
        guest=guest,
        channel=NotificationLog.Channel.SMS,
        status=NotificationLog.Status.LINK_GENERATED,
    )

    return _send_via_fast2sms(invitation, log, guest, is_reminder)


CHANNEL_HANDLERS = {
    "WHATSAPP": _send_via_whatsapp_one_click,
    "EMAIL": _send_via_email,
    "SMS": _send_via_sms,
}

# ---------------------------------------------------------------------
# Invitation record (one per guest + template, shared by every channel)
# ---------------------------------------------------------------------

def _attach_invitation_image(invitation: Invitation, active: ActiveFilledTemplate, guest) -> None:
    """Render the organizer's filled values onto the template's background
    image and store it on the invitation. No-op for templates that have no
    background image."""

    if not active.template.background_image:
        return

    try:
        image_content = render_active_template_image(active, guest.name)

        if invitation.image_file:
            invitation.image_file.delete(save=False)

        invitation.image_file.save(
            card_filename(),
            image_content,
            save=True,
        )

    except Exception:
        logger.exception(
            "Invitation card image failed (invitation=%s, guest=%s)",
            invitation.pk,
            guest.pk,
        )

        invitation.status = Invitation.Status.FAILED
        invitation.save(update_fields=["status", "updated_at"])

        raise InvitationError(
            "Invitation record created, but image rendering failed. "
            "Please contact support.",
            code="render_failed",
        )


def _get_or_create_invitation_for_active(active: ActiveFilledTemplate, guest) -> Invitation:
    """Get or create the Invitation row for this guest under the
    organizer's active filled template.

    The same Invitation (and response token) is reused whichever channel
    the organizer sends over. If the organizer has refilled the template
    since the invitation was last built, its text and image are rebuilt
    in place so guests never receive stale details.
    """

    template = active.template
    event = active.event

    existing = Invitation.objects.filter(guest=guest, template=template).first()

    if existing is not None:
        # Rebuild when the organizer refilled the template, OR when this
        # invitation never got its card image (e.g. it was created before
        # the image existed / storage was not ready) although the template
        # has a background. Without this, such an invitation kept falling
        # back to the event cover photo on the guest's page forever.
        missing_image = bool(active.template.background_image) and not existing.image_file

        if missing_image or existing.updated_at < active.updated_at:
            existing.rendered_text = render_active_template_for_guest(active, guest)
            existing.status = Invitation.Status.GENERATED
            existing.save(update_fields=["rendered_text", "status", "updated_at"])

            _attach_invitation_image(existing, active, guest)

        return existing

    rendered_text = render_active_template_for_guest(active, guest)

    try:
        invitation = Invitation.objects.create(
            event=event,
            guest=guest,
            template=template,
            response_token=generate_response_token(),
            rendered_text=rendered_text,
        )

    except Exception:
        invitation = Invitation.objects.filter(guest=guest, template=template).first()

        if invitation is not None:
            return invitation

        raise

    _attach_invitation_image(invitation, active, guest)

    return invitation


# ---------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------

def ensure_sendable_active_template(event, organizer) -> ActiveFilledTemplate:
    """Return the organizer's active filled template, or raise a clear
    InvitationError if there isn't one usable for this event."""

    active = get_active_filled_template(organizer)

    if active is None:
        raise InvitationError(
            "No template is currently selected. Go to the Templates page, "
            "select a template, fill it in, and confirm before sending.",
            code="no_active_template",
        )

    if active.event_id != event.id:
        raise InvitationError(
            "Your currently active template is set up for a different event. "
            "Go to the Templates page and select/fill a template for this event first.",
            code="active_template_wrong_event",
        )

    return active


def get_guest_last_channel(guest) -> str | None:
    """The channel this guest most recently received an invitation over."""

    log = (
        NotificationLog.objects.filter(
            guest=guest,
            status__in=[NotificationLog.Status.SENT, NotificationLog.Status.CALLING],
        )
        .order_by("-created_at")
        .first()
    )

    return log.channel if log is not None else None


def _record_send(
    event,
    guest,
    organizer,
    template,
    channel: str,
    succeeded: bool,
    is_reminder: bool,
    failure_reason: str = "",
) -> None:
    """Write the InvitationSend audit row that the Phase 24 reports read."""

    InvitationSend.objects.create(
        event=event,
        guest=guest,
        template=template,
        channel=channel,
        status=InvitationSend.Status.SENT if succeeded else InvitationSend.Status.FAILED,
        is_reminder=is_reminder,
        sent_by=organizer,
        sent_at=timezone.now() if succeeded else None,
        failure_reason=failure_reason[:255],
    )


def _check_event_and_guest(event, guest) -> None:
    """Refusals that apply to every send, whatever the channel or template."""

    if event.status in (event.Status.CANCELLED, event.Status.COMPLETED):
        raise NotificationError(
            f"This event is {event.get_status_display().lower()}, so invitations can't be sent. "
            "Re-open the event first.",
            code="event_not_active",
        )

    if event.event_date < timezone.localdate():
        raise NotificationError(
            "This event's date has passed, so invitations and reminders can't be sent.",
            code="event_date_passed",
        )

    # The guest asked not to be contacted again (read fresh: they may have
    # opted out after this guest row was loaded, e.g. during a bulk run).
    if Guest.objects.filter(pk=guest.pk, contact_opt_out_at__isnull=False).exists():
        raise NotificationError(GUEST_OPTED_OUT_MESSAGE, code="guest_opted_out")


def _check_channel(guest, channel: str) -> None:
    if channel == NotificationLog.Channel.VOICE_CALL:
        raise voice_unavailable_error()

    if channel not in CHANNEL_HANDLERS:
        raise NotificationError(
            "Channel must be one of: WHATSAPP, EMAIL, SMS.",
            code="invalid_channel",
        )

    if channel == NotificationLog.Channel.EMAIL and not guest.email:
        raise NotificationError(
            "This guest has no email address on file.",
            code="missing_email",
        )


def send_active_template_to_guest(
    event,
    guest,
    organizer,
    channel: str | None = None,
    is_reminder: bool = False,
) -> NotificationLog:
    """Send the organizer's ONE active filled template to this guest over
    the chosen channel.

    `channel` is now picked by the organizer on the Guests page at send
    time. If omitted, the active template's own channel is used (the old
    behavior), so existing callers keep working.

    Quota: one unit is RESERVED (checked and taken under a row lock) before
    the provider is called, and given back if the send fails, so parallel
    sends can never overspend. Organizer plan/topup quota is checked first,
    then the platform-wide channel pool, so a failure message always says
    which of the two ran out. Voice calls are not available (see
    voice_unavailable_error) and are refused before any quota is touched.
    """

    _check_event_and_guest(event, guest)

    if channel == NotificationLog.Channel.VOICE_CALL:
        raise voice_unavailable_error()

    active = ensure_sendable_active_template(event, organizer)

    channel = channel or active.template.channel
    _check_channel(guest, channel)

    return _locked_send(
        event, guest, organizer, active.template, channel, is_reminder,
        build_invitation=lambda: _get_or_create_invitation_for_active(active, guest),
    )


def _locked_send(event, guest, organizer, template, channel: str, is_reminder: bool, build_invitation) -> NotificationLog:
    # One send per guest + channel at a time (double-taps, two tabs, a
    # reminder run overlapping a manual send). See notifications/send_lock.py.
    with guest_channel_lock(guest.pk, channel, NotificationError):
        if recently_sent(guest.pk, channel):
            raise NotificationError(RECENTLY_SENT_MESSAGE, code="recently_sent")

        return _reserve_and_send(event, guest, organizer, template, channel, is_reminder, build_invitation)


def _reserve_and_send(event, guest, organizer, template, channel: str, is_reminder: bool, build_invitation) -> NotificationLog:
    """Reserve quota, build the invitation, call the provider, record the
    outcome. Only called with the guest + channel send lock held."""

    try:
        reservation = reserve_send_quota(organizer, channel)

    except LimitExceededError as error:
        raise InvitationError(error.message, code=error.code)

    try:
        invitation = build_invitation()
        message = _build_message_for_channel(invitation, channel, is_reminder)
        log = CHANNEL_HANDLERS[channel](invitation, message, organizer, is_reminder=is_reminder)

    except (NotificationError, InvitationError) as error:
        # A provider refusal, or the card could not be rendered (F22): give
        # the quota back and leave a FAILED audit row so reports show it.
        release_send_quota(reservation)

        _record_send(
            event, guest, organizer, template, channel,
            succeeded=False, is_reminder=is_reminder, failure_reason=error.message,
        )

        if guest.invitation_status == guest.InvitationStatus.NOT_SENT:
            guest.invitation_status = guest.InvitationStatus.FAILED
            guest.save(update_fields=["invitation_status", "updated_at"])

        raise

    except Exception:
        # Nothing reached the guest (rendering or an unexpected error):
        # give the quota back, then let the error surface as before.
        release_send_quota(reservation)
        raise

    _record_send(
        event, guest, organizer, template, channel,
        succeeded=True, is_reminder=is_reminder,
    )

    if log.status == NotificationLog.Status.SENT:
        guest.invitation_status = guest.InvitationStatus.SENT
        guest.save(update_fields=["invitation_status", "updated_at"])

    return log


def mark_whatsapp_as_sent(log: NotificationLog) -> NotificationLog:
    """Mark a WhatsApp log as sent after the organizer confirms (retry path only)."""

    log.status = NotificationLog.Status.SENT
    log.save(update_fields=["status", "updated_at"])

    guest = log.guest
    guest.invitation_status = guest.InvitationStatus.SENT
    guest.save(update_fields=["invitation_status", "updated_at"])

    return log


def retry_notification(log: NotificationLog, organizer) -> NotificationLog:
    """Retry a FAILED send.

    The retry goes through exactly the same path as a first send
    (send_active_template_to_guest): the plan quota and platform pool are
    checked and spent, the audit row is written and the guest's status is
    updated. It uses the organizer's CURRENT active template. When it
    succeeds, the old failed row is removed so the send log doesn't show
    the same guest as both failed and sent (the InvitationSend audit rows
    keep the full history).
    """

    if log.status != NotificationLog.Status.FAILED:
        raise NotificationError(
            "Only a failed send can be retried.",
            code="not_retryable",
        )

    event = log.invitation.event

    new_log = send_active_template_to_guest(
        event=event,
        guest=log.guest,
        organizer=organizer,
        channel=log.channel,
    )

    new_log.retry_count = log.retry_count + 1
    new_log.save(update_fields=["retry_count", "updated_at"])

    log.delete()

    return new_log


# ---------------------------------------------------------------------
# Bulk sending (Email / SMS)
# ---------------------------------------------------------------------

def _resolve_bulk_queryset(
    event,
    channel: str,
    guest_ids,
    category_ids,
    include_uncategorized: bool,
    select_all: bool,
    skip_already_sent: bool,
    after_id: int,
):
    """The guests this bulk request targets, in a stable id order, that
    come AFTER `after_id` (the cursor the frontend advances batch by batch)."""

    queryset = Guest.objects.filter(event=event, id__gt=after_id)

    if not select_all:
        selector = Q()

        if guest_ids:
            selector |= Q(id__in=guest_ids)

        if category_ids:
            selector |= Q(category_id__in=category_ids)

        if include_uncategorized:
            selector |= Q(category__isnull=True)

        queryset = queryset.filter(selector)

    if skip_already_sent:
        already_sent = NotificationLog.objects.filter(
            invitation__event=event,
            channel=channel,
            status__in=[NotificationLog.Status.SENT, NotificationLog.Status.CALLING],
        ).values("guest_id")

        queryset = queryset.exclude(id__in=already_sent)

    return queryset.order_by("id")


def send_bulk_invitations(
    event,
    organizer,
    channel: str,
    *,
    guest_ids=None,
    category_ids=None,
    include_uncategorized: bool = False,
    select_all: bool = False,
    skip_already_sent: bool = True,
    after_id: int = 0,
    batch_size: int = 10,
) -> dict:
    """Send one BATCH of a bulk send and report what happened.

    The frontend calls this repeatedly, passing back `next_after_id`
    until `has_more` is false. That keeps every request short (no
    timeouts), lets the UI show real progress, and needs no Celery.

    A quota / platform-pool / no-template problem ends the whole run
    (the remaining guests are reported as not attempted); a problem with
    one guest (no email, provider error) is recorded and the run goes on.
    """

    if channel == NotificationLog.Channel.WHATSAPP:
        raise NotificationError(
            "WhatsApp invitations are sent one guest at a time.",
            code="bulk_not_supported",
        )

    if channel == NotificationLog.Channel.VOICE_CALL:
        raise voice_unavailable_error()

    ensure_sendable_active_template(event, organizer)

    queryset = _resolve_bulk_queryset(
        event, channel, guest_ids, category_ids,
        include_uncategorized, select_all, skip_already_sent, after_id,
    )

    total_matching = queryset.count()
    batch = list(queryset[:batch_size])

    results = []
    sent = failed = skipped = 0
    stopped_reason = ""
    last_id = after_id

    # Each request must finish well inside the web server's timeout, even
    # when rendering cards or calling a slow provider is slow: stop taking
    # new guests once the time budget is used up and let the next batch
    # carry on from the cursor.
    deadline = time.monotonic() + config("BULK_BATCH_TIME_BUDGET", default=20, cast=float)
    attempted = 0

    for guest in batch:
        if attempted and time.monotonic() > deadline:
            break

        attempted += 1
        last_id = guest.id

        try:
            send_active_template_to_guest(
                event=event,
                guest=guest,
                organizer=organizer,
                channel=channel,
            )

        except (InvitationError, NotificationError) as error:
            if error.code in BULK_STOP_CODES:
                stopped_reason = error.message
                break

            if error.code in BULK_SKIP_MESSAGES:
                skipped += 1
                results.append(
                    {
                        "guest_id": guest.id,
                        "guest_name": guest.name,
                        "outcome": "skipped",
                        "message": BULK_SKIP_MESSAGES[error.code],
                    }
                )
            else:
                failed += 1
                results.append(
                    {"guest_id": guest.id, "guest_name": guest.name, "outcome": "failed", "message": error.message}
                )

            continue

        sent += 1
        results.append(
            {"guest_id": guest.id, "guest_name": guest.name, "outcome": "sent", "message": ""}
        )

    stopped = bool(stopped_reason)
    has_more = (not stopped) and queryset.filter(id__gt=last_id).exists()

    return {
        "channel": channel,
        "total_matching": total_matching,
        "processed": len(results),
        "sent": sent,
        "failed": failed,
        "skipped": skipped,
        "results": results,
        "has_more": has_more,
        "next_after_id": last_id if has_more else None,
        "stopped": stopped,
        "stopped_reason": stopped_reason,
        "not_attempted": (total_matching - len(results)) if stopped else 0,
    }


# ---------------------------------------------------------------------
# Reminders
# ---------------------------------------------------------------------

def _invitation_already_sent_to(event, guest) -> Invitation | None:
    """The Invitation this guest was last successfully sent (its text, card
    and response token), or None.

    Uses the template of the latest successful original send; when that
    template is gone (SET_NULL), the guest's most recently updated
    invitation for this event."""

    original = (
        InvitationSend.objects.filter(
            event=event, guest=guest, status=InvitationSend.Status.SENT, is_reminder=False,
        )
        .order_by("-sent_at", "-created_at")
        .first()
    )

    invitations = Invitation.objects.filter(event=event, guest=guest).select_related("template", "event", "guest")

    if original is not None and original.template_id is not None:
        found = invitations.filter(template_id=original.template_id).first()

        if found is not None:
            return found

    return invitations.order_by("-updated_at").first()


def send_reminder_to_guest(event, guest, organizer, channel: str | None = None) -> NotificationLog:
    """Send a reminder to a guest who has not answered yet.

    By default the reminder goes out over the SAME channel the guest's
    invitation last went out on (not necessarily the template's own
    channel any more, since the organizer picks the channel at send time).

    What is sent (audit F5): when the organizer's active template is for
    THIS event, it is used as before (so a refilled template is picked up).
    Otherwise - the organizer has moved on to another event - the guest's
    existing invitation is sent again (same text, card and response link),
    so reminders for earlier events keep working. The InvitationSend audit
    row (is_reminder=True) is written by the send path itself.
    """

    if guest.response_status != guest.ResponseStatus.PENDING:
        raise NotificationError(
            "This guest has already responded, so no reminder is needed.",
            code="guest_already_responded",
        )

    if channel is None:
        channel = get_guest_last_channel(guest)

    if channel is None:
        raise NotificationError(
            "This guest hasn't been sent an invitation yet - send the invitation first.",
            code="no_previous_invitation",
        )

    active = get_active_filled_template(organizer)

    if active is not None and active.event_id == event.id:
        return send_active_template_to_guest(
            event=event,
            guest=guest,
            organizer=organizer,
            channel=channel,
            is_reminder=True,
        )

    _check_event_and_guest(event, guest)
    _check_channel(guest, channel)

    invitation = _invitation_already_sent_to(event, guest)

    if invitation is None:
        raise NotificationError(
            "This guest hasn't been sent an invitation yet - send the invitation first.",
            code="no_previous_invitation",
        )

    return _locked_send(
        event, guest, organizer, invitation.template, channel, True,
        build_invitation=lambda: invitation,
    )

# ---------------------------------------------------------------------
# Old voice calls
# ---------------------------------------------------------------------

STALE_CALL_REASON = "No call result was received from the voice provider."


def close_stale_voice_calls(older_than_minutes: int = 120, dry_run: bool = False) -> int:
    """Turn old voice-call logs still marked CALLING into FAILED.

    Voice calls are switched off and there is no provider callback any more,
    so a CALLING row can never finish on its own; left alone it would count
    as "already sent" for bulk skip and as the guest's last channel. A guest
    still NOT_SENT becomes FAILED, as for any other failed send. Returns how
    many logs were (or, with dry_run, would be) closed. Idempotent.
    """

    cutoff = timezone.now() - timedelta(minutes=older_than_minutes)
    stale = NotificationLog.objects.filter(
        channel=NotificationLog.Channel.VOICE_CALL,
        status=NotificationLog.Status.CALLING,
        created_at__lt=cutoff,
    )

    if dry_run:
        return stale.count()

    guest_ids = list(stale.values_list("guest_id", flat=True))
    closed = stale.update(
        status=NotificationLog.Status.FAILED,
        failure_reason=STALE_CALL_REASON,
        updated_at=timezone.now(),
    )

    Guest.objects.filter(
        pk__in=guest_ids,
        invitation_status=Guest.InvitationStatus.NOT_SENT,
    ).update(invitation_status=Guest.InvitationStatus.FAILED, updated_at=timezone.now())

    return closed
