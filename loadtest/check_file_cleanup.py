"""Which delete paths remove stored files, and which leave them on disk?

    DJANGO_SETTINGS_MODULE=loadtest_settings python loadtest/check_file_cleanup.py --run-dir R

Runs every delete path for real, on the THROWAWAY load-test database and its
local media folder only (the guard checks that first). For each case it
creates a small tagged "world" (organizer with profile image, event with cover,
a gallery photo + thumbnail, an invitation card image + PDF, a custom template
with preview + background image), calls the path, and lists which of the files
owned by the deleted objects are still in storage. Writes <run>/file_cleanup.json.
Leftover test files are removed at the end (only under lt-cleanup/).
"""

import argparse
import json
import sys
import traceback
from datetime import time as dtime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "backend"))

import guard  # noqa: E402
import images  # noqa: E402

PREFIX = "lt-cleanup"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", required=True)
    args = parser.parse_args()
    if guard._report("services", guard.check_services(guard.django_values())):
        sys.exit(2)

    from django.contrib import admin
    from django.contrib.auth import get_user_model
    from django.core.files.base import ContentFile
    from django.core.files.storage import default_storage
    from django.test import RequestFactory
    from django.utils import timezone

    from admin_panel import services as admin_services
    from events.models import Event
    from events.services import delete_event
    from gallery.models import GalleryMedia
    from gallery.services import delete_media
    from guests.models import Guest
    from guests.services import delete_guest
    from invitations.models import Invitation, InvitationTemplate
    from invitations.services import delete_custom_template, generate_response_token
    from users.anonymize import anonymize_user

    User = get_user_model()
    run_dir = Path(args.run_dir)
    tiny_path = run_dir / ".cleanup-tiny.jpg"
    images.generated_photo(tiny_path, 3, size=(32, 24))
    tiny = tiny_path.read_bytes()
    tiny_path.unlink()
    counter = {"n": 0}

    def stored(case, kind):
        counter["n"] += 1
        return default_storage.save(f"{PREFIX}/{case}/{kind}-{counter['n']}.jpg", ContentFile(tiny))

    admin_user = User.objects.create_user(mobile_number="7000399999", password="Unused-Pass-91!",
                                          full_name="[LOADTEST] cleanup admin", email="lt-admin@loadtest.invalid")
    User.objects.filter(pk=admin_user.pk).update(role="ADMIN", is_staff=True, is_superuser=True)
    admin_user.refresh_from_db()
    request = RequestFactory().post("/")
    request.user = admin_user

    def world(case, n, own_template_used=True):
        org = User.objects.create_user(mobile_number=f"70003{n:05d}", password="Unused-Pass-91!",
                                       full_name=f"[LOADTEST] cleanup {case}", email=f"lt-clean-{n}@loadtest.invalid")
        org.role, org.is_verified = "ORGANIZER", True
        org.profile_image.name = stored(case, "profile")
        org.save()
        event = Event.objects.create(organizer=org, name=f"[LOADTEST] cleanup {case}", event_type="WEDDING",
                                     event_date=timezone.localdate() + timedelta(days=30), event_time=dtime(18),
                                     status="PUBLISHED")
        event.cover_image.name = stored(case, "cover")
        event.save()
        media = GalleryMedia.objects.create(event=event, uploaded_by=org, media_type="IMAGE",
                                            file=stored(case, "gallery"), thumbnail=stored(case, "thumb"),
                                            file_size=len(tiny))
        template = InvitationTemplate.objects.create(
            name=f"[LOADTEST] cleanup {case}", channel="SMS", body_text="Hi", owner=org, is_custom=True,
            preview_image=stored(case, "tpl-preview"), background_image=stored(case, "tpl-background"))
        card_template = template if own_template_used else InvitationTemplate.objects.create(
            name=f"[LOADTEST] cleanup shared {case}", channel="SMS", body_text="Hi")
        guest = Guest.objects.create(event=event, name="Guest", mobile_number=f"9170004{n:05d}")
        invitation = Invitation.objects.create(event=event, guest=guest, template=card_template,
                                               response_token=generate_response_token(),
                                               image_file=stored(case, "card-image"), pdf_file=stored(case, "card-pdf"))
        files = {
            "profile": org.profile_image.name, "cover": event.cover_image.name,
            "gallery": media.file.name, "thumb": media.thumbnail.name,
            "card-image": invitation.image_file.name, "card-pdf": invitation.pdf_file.name,
            "tpl-preview": template.preview_image.name, "tpl-background": template.background_image.name,
        }
        return {"org": org, "event": event, "media": media, "template": template, "guest": guest, "files": files}

    EVENT = ("cover", "gallery", "thumb", "card-image", "card-pdf")
    USER = EVENT + ("profile", "tpl-preview", "tpl-background")
    cases = [
        # (name, how it is reached, files that must go, own template used by the card?, action)
        ("organizer_delete_event", "DELETE /api/events/<id>/ (events.services.delete_event)", EVENT, True,
         lambda w: delete_event(w["event"])),
        ("delete_my_account", "POST /api/auth/delete-account/ (users.anonymize.anonymize_user)", USER, True,
         lambda w: anonymize_user(w["org"])),
        ("admin_panel_delete_user", "DELETE /api/admin-panel/users/<id>/ (admin_panel.services.delete_user)",
         USER, False, lambda w: admin_services.delete_user(admin_user, w["org"])),
        ("admin_panel_delete_user_own_template_used", "same, organizer's own template was used for a card",
         USER, True, lambda w: admin_services.delete_user(admin_user, w["org"])),
        ("organizer_delete_media", "DELETE /api/events/<id>/gallery/<id>/ and admin-panel media delete (delete_media)",
         ("gallery", "thumb"), True, lambda w: delete_media(w["media"])),
        ("organizer_delete_custom_template", "DELETE /api/invitation-templates/<id>/ (unused template)",
         ("tpl-preview", "tpl-background"), False,
         lambda w: delete_custom_template(w["org"], w["template"].pk)),
        ("admin_panel_delete_template", "DELETE /api/admin-panel/templates/<id>/ (unused template)",
         ("tpl-preview", "tpl-background"), False, lambda w: admin_services.delete_template(admin_user, w["template"])),
        ("organizer_delete_guest", "DELETE /api/events/<id>/guests/<id>/ (guests.services.delete_guest)",
         ("card-image", "card-pdf"), True, lambda w: delete_guest(w["guest"])),
        ("django_admin_delete_event", "Django /admin/ Event delete page (ModelAdmin.delete_model)", EVENT, True,
         lambda w: admin.site._registry[Event].delete_model(request, w["event"])),
        ("django_admin_delete_events_bulk", "Django /admin/ Events 'delete selected' (delete_queryset)", EVENT, True,
         lambda w: admin.site._registry[Event].delete_queryset(request, Event.objects.filter(pk=w["event"].pk))),
        ("django_admin_delete_user", "Django /admin/ User delete page (delete_model)", USER, False,
         lambda w: admin.site._registry[User].delete_model(request, w["org"])),
        ("django_admin_delete_media", "Django /admin/ Gallery media 'delete selected'", ("gallery", "thumb"), True,
         lambda w: admin.site._registry[GalleryMedia].delete_queryset(
             request, GalleryMedia.objects.filter(pk=w["media"].pk))),
        ("django_admin_delete_template", "Django /admin/ Invitation template delete (unused)",
         ("tpl-preview", "tpl-background"), False,
         lambda w: admin.site._registry[InvitationTemplate].delete_model(request, w["template"])),
        ("django_admin_delete_guest", "Django /admin/ Guest delete", ("card-image", "card-pdf"), True,
         lambda w: admin.site._registry[Guest].delete_model(request, w["guest"])),
    ]

    results = []
    for n, (name, route, must_go, own_used, action) in enumerate(cases, start=1):
        # own_used=False: the card uses a shared template, the custom one is unused.
        w = world(name, n, own_template_used=own_used)
        error = None
        try:
            action(w)
        except Exception as exc:  # noqa: BLE001 - recorded as evidence
            error = f"{exc.__class__.__name__}: {str(exc)[:160]}"
            traceback.print_exc(limit=1, file=sys.stderr)
        left = [kind for kind in must_go if default_storage.exists(w["files"][kind])]
        results.append({"case": name, "route": route, "error": error, "must_remove": list(must_go),
                        "left_on_disk": left, "ok": not error and not left})
        print(f"{'OK  ' if results[-1]['ok'] else 'FAIL'} {name}: left {left or '-'}{' ERROR ' + error if error else ''}")

    (run_dir / "file_cleanup.json").write_text(json.dumps(results, indent=1))

    # Tidy up: tagged rows (events before users: Invitation.template is PROTECT),
    # then whatever test files remain under lt-cleanup/.
    tagged = User.objects.filter(email__endswith="@loadtest.invalid", full_name__startswith="[LOADTEST] cleanup")
    for user in tagged:
        for event in Event.objects.filter(organizer=user):
            delete_event(event)
        InvitationTemplate.objects.filter(owner=user).delete()
        user.delete()
    InvitationTemplate.objects.filter(name__startswith="[LOADTEST] cleanup").delete()
    for folder in default_storage.listdir(PREFIX)[0]:
        for name in default_storage.listdir(f"{PREFIX}/{folder}")[1]:
            default_storage.delete(f"{PREFIX}/{folder}/{name}")


if __name__ == "__main__":
    main()
