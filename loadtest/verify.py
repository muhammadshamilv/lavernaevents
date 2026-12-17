"""After-run checks from the database and the SMS mock log. Writes <run>/<what>/verify.json.

    DJANGO_SETTINGS_MODULE=loadtest_settings python loadtest/verify.py --run-dir R bulk
    ... verify.py --run-dir R upload        (photos stored, face-scan states)
    ... verify.py --run-dir R rsvp          (answers recorded)

bulk: for each bulk event, every guest must have exactly one SENT SMS
(InvitationSend, NotificationLog and the mock log agree), and the organizer's
quota used must equal the SMS sent (seed gives each bulk organizer no other sends).
"""

import argparse
import collections
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "backend"))

import guard  # noqa: E402


def mock_lines(run_dir: Path):
    path = run_dir / "sms_mock.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def number_hash(mobile: str) -> str:
    digits = "".join(c for c in mobile if c.isdigit())[-10:]
    return hashlib.sha256(digits.encode()).hexdigest()[:16]


def check_bulk(seed, run_dir):
    from django.db.models import Count

    from guests.models import Guest
    from invitations.models import InvitationSend
    from memberships.models import Subscription
    from notifications.models import NotificationLog

    lines = mock_lines(run_dir)
    mock_by_number = collections.Counter(line["number"] for line in lines)
    out = {"mock_total": len(lines)}
    for key, run in seed["bulk"].items():
        guests = list(Guest.objects.filter(event_id=run["event_id"]).values_list("id", "mobile_number"))
        sends = InvitationSend.objects.filter(event_id=run["event_id"], channel="SMS", is_reminder=False)
        sent_per_guest = dict(sends.filter(status="SENT").values("guest").annotate(n=Count("id"))
                              .values_list("guest", "n"))
        logs = NotificationLog.objects.filter(guest__event_id=run["event_id"], channel="SMS")
        log_sent_per_guest = dict(logs.filter(status="SENT").values("guest").annotate(n=Count("id"))
                                  .values_list("guest", "n"))
        mock_counts = [mock_by_number.get(number_hash(m), 0) for _, m in guests]
        sub = Subscription.objects.filter(user__mobile_number=run["mobile"], status="ACTIVE").first()
        sms_sent = sum(sent_per_guest.values())
        result = {
            "guests": len(guests),
            "guests_with_one_send": sum(1 for g, _ in guests if sent_per_guest.get(g) == 1),
            "guests_with_no_send": sum(1 for g, _ in guests if not sent_per_guest.get(g)),
            "guests_with_duplicate_sends": sum(1 for g, _ in guests if sent_per_guest.get(g, 0) > 1),
            "log_duplicates": sum(1 for g, _ in guests if log_sent_per_guest.get(g, 0) > 1),
            "mock_sms_for_these_guests": sum(mock_counts),
            "mock_duplicate_numbers": sum(1 for c in mock_counts if c > 1),
            "invitation_sends_by_status": dict(sends.values_list("status").annotate(n=Count("id"))),
            "notification_logs_by_status": dict(logs.values_list("status").annotate(n=Count("id"))),
            "sms_sent": sms_sent,
            "quota_used": sub.invitations_used if sub else None,
        }
        result["no_duplicates"] = (result["guests_with_duplicate_sends"] == 0 and result["log_duplicates"] == 0
                                   and result["mock_duplicate_numbers"] == 0)
        result["quota_matches"] = result["quota_used"] == sms_sent == result["mock_sms_for_these_guests"]
        result["all_guests_reached"] = result["guests_with_one_send"] == len(guests)
        out[key] = result
    return out


def check_upload(seed, run_dir):
    from django.db.models import Count

    from gallery.models import FaceEmbedding, GalleryMedia

    out = {}
    for org in seed["upload"]:
        media = GalleryMedia.objects.filter(event_id=org["event_id"])
        out[org["mobile"][-3:]] = {
            "stored": media.count(),
            "face_scan": dict(media.values_list("face_scan_status").annotate(n=Count("id"))),
            "embeddings": FaceEmbedding.objects.filter(media__event_id=org["event_id"]).count(),
            "missing_files": sum(1 for m in media if not m.file.storage.exists(m.file.name)),
        }
    return out


def check_rsvp(seed, run_dir):
    from django.db.models import Count

    from guests.models import Guest

    guests = Guest.objects.filter(event_id=seed["rsvp"]["event_id"])
    return {"guests": guests.count(), "by_status": dict(guests.values_list("response_status").annotate(n=Count("id")))}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--out-dir")
    parser.add_argument("what", choices=["bulk", "upload", "rsvp"])
    args = parser.parse_args()
    if guard._report("services", guard.check_services(guard.django_values())):
        sys.exit(2)

    run_dir = Path(args.run_dir)
    seed = json.loads((run_dir / "seed.json").read_text())
    result = {"bulk": check_bulk, "upload": check_upload, "rsvp": check_rsvp}[args.what](seed, run_dir)
    out_dir = Path(args.out_dir or run_dir / args.what)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "verify.json").write_text(json.dumps(result, indent=1, default=str))
    print(f"verify {args.what}: {json.dumps(result, default=str)[:600]}")


if __name__ == "__main__":
    main()
