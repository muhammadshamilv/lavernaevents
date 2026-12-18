"""Create tagged load-test data and write <run-dir>/seed.json for the k6 scripts.

    # local (run.sh does this):
    DJANGO_SETTINGS_MODULE=loadtest_settings python loadtest/seed.py --run-dir loadtest/results/<run>
    # staging VPS, with the VPS settings (see README): needs LOADTEST_CONFIRM=yes
    python loadtest/seed.py --run-dir ... --remote

Everything created is tagged: users have @loadtest.invalid emails and 70001/70002
mobile prefixes, events and templates start with "[LOADTEST]", the plan's slug is
"loadtest". `cleanup.py` removes exactly that. Nothing is sent and no file
leaves local storage. The shared organizer password is random per run and is
written only to seed.json (git-ignored, mode 600), never printed.
"""

import argparse
import json
import os
import random
import secrets
import sys
import time
from datetime import time as dtime, timedelta
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "backend"))

import guard  # noqa: E402
import images  # noqa: E402

TAG = "[LOADTEST]"
EMAIL_DOMAIN = "loadtest.invalid"
PLAN_SLUG = "loadtest"
ORG_PREFIX = "70001"
GUEST_PREFIX = "70002"


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--remote", action="store_true", help="staging VPS (needs LOADTEST_CONFIRM=yes)")
    parser.add_argument("--organizers", type=int, default=100)
    parser.add_argument("--guests-per-dashboard-event", type=int, default=20)
    parser.add_argument("--rsvp-guests", type=int, default=500)
    parser.add_argument("--bulk-guests", type=int, default=500)
    parser.add_argument("--upload-organizers", type=int, default=5)
    parser.add_argument("--upload-images", type=int, default=12, help="distinct generated photos (reused)")
    parser.add_argument("--selfie-photos", type=int, default=300)
    parser.add_argument("--embeddings-per-photo", type=int, default=4)
    parser.add_argument("--big-selfies", type=int, default=0,
                        help="camera-sized selfies just under the 8 MiB limit (selfie pool memory check)")
    return parser.parse_args()


def main():
    args = parse_args()
    run_dir = Path(args.run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)

    if args.remote and os.environ.get("LOADTEST_CONFIRM") != "yes":
        sys.exit("seed: a remote database needs LOADTEST_CONFIRM=yes.")
    if guard._report("services", guard.check_services(guard.django_values(), remote=args.remote)):
        sys.exit(2)

    from django.contrib.auth import get_user_model
    from django.contrib.auth.hashers import make_password
    from django.core.files.base import ContentFile
    from django.core.files.storage import default_storage
    from django.db import transaction
    from django.utils import timezone

    from events.models import Event
    from gallery.face_scan import face_search_available, scan_pending
    from gallery.models import FaceEmbedding, GalleryMedia
    from gallery.services import upload_media
    from guests.models import Guest
    from invitations.models import ActiveFilledTemplate, Invitation, InvitationTemplate
    from invitations.services import generate_response_token
    from memberships.models import MembershipPlan, Subscription
    from qr_codes.models import EventQRCode

    User = get_user_model()
    if User.objects.filter(email__endswith="@" + EMAIL_DOMAIN).exists():
        sys.exit("seed: load-test data already exists; run cleanup.py --apply first.")

    started = time.time()
    rng = random.Random(20261217)
    password = secrets.token_urlsafe(12) + "Aa1!"
    event_date = timezone.localdate() + timedelta(days=30)

    plan = MembershipPlan.objects.create(
        name=f"{TAG} plan", slug=PLAN_SLUG, price=Decimal("0"), duration_days=365,
        guest_limit=100000, event_limit=1000, total_invitations=100000, template_limit=100,
        voice_call_limit=0, storage_limit_mb=200000, gallery_enabled=True, qr_code_enabled=True,
        photographer_access_enabled=False, is_active=False,  # never offered to real users
    )

    hashed = make_password(password)
    users = User.objects.bulk_create([
        User(mobile_number=f"{ORG_PREFIX}{n:05d}", email=f"lt-org-{n:03d}@{EMAIL_DOMAIN}",
             full_name=f"{TAG} Organizer {n}", role="ORGANIZER", is_verified=True, password=hashed)
        for n in range(1, args.organizers + 1)
    ])
    users = list(User.objects.filter(email__endswith="@" + EMAIL_DOMAIN).order_by("mobile_number"))
    Subscription.objects.bulk_create([
        Subscription(user=u, plan=plan, status=Subscription.Status.ACTIVE,
                     expires_at=timezone.now() + timedelta(days=365))
        for u in users
    ])

    guest_seq = iter(range(1, 10**5))

    def make_event(org, name, **extra):
        return Event.objects.create(
            organizer=org, name=f"{TAG} {name}", event_type="WEDDING", event_date=event_date,
            event_time=dtime(18, 0), status="PUBLISHED", venue_name="Load Test Hall", **extra,
        )

    def make_guests(event, count, statuses=("PENDING",)):
        rows = []
        for i in range(count):
            n = next(guest_seq)
            rows.append(Guest(event=event, name=f"Guest {n}", mobile_number=f"91{GUEST_PREFIX}{n:05d}",
                              email=f"guest-{n}@{EMAIL_DOMAIN}", response_status=rng.choice(statuses)))
        Guest.objects.bulk_create(rows, batch_size=500)
        return list(Guest.objects.filter(event=event).order_by("id"))

    def make_template(org, event):
        template = InvitationTemplate.objects.create(
            name=f"{TAG} SMS", channel="SMS", body_text="Hi {guest_name}, you are invited to {event_name}",
            owner=org, is_custom=True,
        )
        ActiveFilledTemplate.objects.create(
            organizer=org, event=event, template=template,
            rendered_preview_text="Hi {guest_name}, you are invited",
        )
        return template

    with transaction.atomic():
        # Dashboards: one event with some answered guests for every organizer.
        dashboard = []
        for org in users:
            event = make_event(org, f"Dashboard {org.mobile_number[-3:]}")
            make_guests(event, args.guests_per_dashboard_event, ("PENDING", "ACCEPTED", "REJECTED", "MAYBE"))
            dashboard.append({"mobile": org.mobile_number, "event_id": event.pk})

        # RSVP: organizer 1, guests with invitations and response tokens.
        org1 = users[0]
        rsvp_event = make_event(org1, "RSVP burst")
        rsvp_template = make_template(org1, rsvp_event)
        rsvp_guests = make_guests(rsvp_event, args.rsvp_guests)
        Guest.objects.filter(event=rsvp_event).update(invitation_status="SENT")
        Invitation.objects.bulk_create(
            [Invitation(event=rsvp_event, guest=g, template=rsvp_template, response_token=generate_response_token())
             for g in rsvp_guests], batch_size=500,
        )
        rsvp_tokens = list(Invitation.objects.filter(event=rsvp_event).values_list("response_token", flat=True))

        # Bulk send: organizers 6 (one loop) and 7 (two loops at once).
        bulk = {}
        for key, org in (("single", users[5]), ("double", users[6])):
            event = make_event(org, f"Bulk send {key}")
            make_template(org, event)
            make_guests(event, args.bulk_guests)
            bulk[key] = {"mobile": org.mobile_number, "event_id": event.pk, "guests": args.bulk_guests}

        # Uploads: organizers 1..N, one empty gallery event each.
        upload = []
        for org in users[: args.upload_organizers]:
            event = make_event(org, f"Upload {org.mobile_number[-3:]}")
            upload.append({"mobile": org.mobile_number, "event_id": event.pk})

        # Selfie: organizer 2's event with a QR code and a gallery.
        org2 = users[1]
        selfie_event = make_event(org2, "Selfie search")
        qr = EventQRCode.objects.create(event=selfie_event, is_active=True)

    # Gallery for the selfie event: small stored files + synthetic embeddings
    # (random 128-d vectors: match nobody, but the matching cost is real).
    tiny = run_dir / ".tiny.jpg"
    images.generated_photo(tiny, 1, size=(64, 48))
    tiny_bytes = tiny.read_bytes()
    tiny.unlink()
    medias = []
    for i in range(args.selfie_photos):
        name = default_storage.save(f"gallery/loadtest/{selfie_event.pk}-{i}.jpg", ContentFile(tiny_bytes))
        medias.append(GalleryMedia(event=selfie_event, uploaded_by=org2, media_type="IMAGE", file=name,
                                   file_size=len(tiny_bytes), face_scan_status="PROCESSED"))
    GalleryMedia.objects.bulk_create(medias, batch_size=500)
    np_rng = __import__("numpy").random.default_rng(7)
    embeddings = [
        FaceEmbedding(media=m, encoding_json=json.dumps([round(float(x), 6) for x in np_rng.normal(0, 0.09, 128)]))
        for m in GalleryMedia.objects.filter(event=selfie_event)
        for _ in range(args.embeddings_per_photo)
    ]
    FaceEmbedding.objects.bulk_create(embeddings, batch_size=1000)

    # Real faces only from your fixtures: uploaded and scanned here, so the
    # selfie search has true matches to find.
    fixtures = images.face_fixtures()
    library = face_search_available()
    selfie_dir = run_dir / "selfies"
    selfie_files = []
    if fixtures:
        for path in fixtures:
            with path.open("rb") as handle:
                upload_media(event=selfie_event, uploaded_by=org2, media_type="IMAGE",
                             file=ContentFile(handle.read(), name=path.name), thumbnail=None, caption="")
            selfie_files.append(images.prepared_selfie(path, selfie_dir / f"selfie-{len(selfie_files)}.jpg").name)
        if library:
            scan_pending(limit=None, event_id=selfie_event.pk, respect_plan=False)
    else:
        for i in range(5):
            selfie_files.append(images.generated_selfie(selfie_dir / f"selfie-{i}.jpg", 100 + i).name)

    big_files = [images.camera_selfie(selfie_dir / f"camera-{i}.jpg", 300 + i).name
                 for i in range(args.big_selfies)]

    upload_dir = run_dir / "upload_images"
    upload_files = [images.generated_photo(upload_dir / f"photo-{i}.jpg", 1000 + i).name
                    for i in range(args.upload_images)]

    data = {
        "created_at": timezone.now().isoformat(),
        "password": password,
        "organizers": dashboard,
        "rsvp": {"event_id": rsvp_event.pk, "tokens": rsvp_tokens},
        "bulk": bulk,
        "upload": upload,
        "selfie": {
            "event_id": selfie_event.pk, "qr_token": str(qr.token),
            "gallery_photos": GalleryMedia.objects.filter(event=selfie_event).count(),
            "embeddings": FaceEmbedding.objects.filter(media__event=selfie_event).count(),
            "face_fixtures": len(fixtures), "face_library": library, "files": selfie_files,
            "big_files": big_files,
            "big_file_bytes": [(selfie_dir / f).stat().st_size for f in big_files],
        },
        "upload_files": upload_files,
        "upload_file_bytes": sum((upload_dir / f).stat().st_size for f in upload_files),
        "seconds": round(time.time() - started, 1),
    }
    seed_path = run_dir / "seed.json"
    seed_path.write_text(json.dumps(data, indent=1))
    os.chmod(seed_path, 0o600)
    print(
        f"seed: {len(users)} organizers, {Guest.objects.filter(email__endswith='@' + EMAIL_DOMAIN).count()} guests, "
        f"{len(rsvp_tokens)} RSVP tokens, selfie gallery {data['selfie']['gallery_photos']} photos / "
        f"{data['selfie']['embeddings']} embeddings, face fixtures {len(fixtures)}, "
        f"face library {'available' if library else 'NOT available'} ({data['seconds']} s)"
    )


if __name__ == "__main__":
    main()
