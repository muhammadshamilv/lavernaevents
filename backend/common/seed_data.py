"""First-run data for a fresh database (used by `manage.py seed_defaults`).

!!! EVERY PRICE AND LIMIT BELOW IS A PLACEHOLDER !!!
They exist so a new install has something to look at. They are NOT the real
commercial prices. Paid plans and top-up packs are therefore created
INACTIVE (hidden from organizers, cannot be bought) until the owner sets the
real numbers in the admin panel and switches them on. The command never
changes a plan or pack that already exists, so it cannot overwrite prices an
admin has set.
"""

from decimal import Decimal

PLACEHOLDER_NOTE = "PLACEHOLDER values: set the real price and limits in the admin panel, then activate."

# slug -> fields. The free plan is the only one active from the start.
PLANS = [
    {
        "slug": "free", "name": "Free", "price": Decimal("0"), "duration_days": 30,
        "guest_limit": 25, "event_limit": 1, "total_invitations": 25, "template_limit": 3,
        "voice_call_limit": 0, "storage_limit_mb": 200, "gallery_enabled": True,
        "qr_code_enabled": False, "photographer_access_enabled": False,
        "is_active": True, "display_order": 0,
        "description": "Try LavernaEvents with one small event.",
    },
    {
        "slug": "starter", "name": "Starter", "price": Decimal("499"), "duration_days": 30,
        "guest_limit": 100, "event_limit": 2, "total_invitations": 200, "template_limit": 10,
        "voice_call_limit": 0, "storage_limit_mb": 1000, "gallery_enabled": True,
        "qr_code_enabled": True, "photographer_access_enabled": False,
        "is_active": False, "display_order": 1,
        "description": "For a family function.",
    },
    {
        "slug": "plus", "name": "Plus", "price": Decimal("1499"), "duration_days": 30,
        "guest_limit": 300, "event_limit": 5, "total_invitations": 800, "template_limit": 25,
        "voice_call_limit": 0, "storage_limit_mb": 5000, "gallery_enabled": True,
        "qr_code_enabled": True, "photographer_access_enabled": True,
        "is_active": False, "display_order": 2,
        "description": "For bigger events with a photographer.",
    },
]

# (name, quantity, price): invitation top-ups. Voice-call packs are not
# seeded (voice calling is switched off).
TOPUP_PACKS = [
    {"name": "50 Invitations", "kind": "INVITATIONS", "quantity": 50, "price": Decimal("99"), "is_active": False, "display_order": 1},
    {"name": "200 Invitations", "kind": "INVITATIONS", "quantity": 200, "price": Decimal("299"), "is_active": False, "display_order": 2},
    {"name": "500 Invitations", "kind": "INVITATIONS", "quantity": 500, "price": Decimal("599"), "is_active": False, "display_order": 3},
]
