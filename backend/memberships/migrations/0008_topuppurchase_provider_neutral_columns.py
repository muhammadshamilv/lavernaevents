"""Provider-neutral payment columns (Phase 2: Cashfree -> Razorpay).

Safe on existing data:
* the two RenameField steps only rename columns (no data is copied or lost);
* "provider" is added with the default CASHFREE so every existing row is
  marked as a Cashfree-era (history) row, then the default becomes RAZORPAY
  for new rows;
* "last_failure_reason" is a new optional column.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("memberships", "0007_alter_topuppurchase_user"),
    ]

    operations = [
        migrations.RenameField(
            model_name="topuppurchase",
            old_name="stripe_checkout_session_id",
            new_name="provider_order_id",
        ),
        migrations.RenameField(
            model_name="topuppurchase",
            old_name="stripe_payment_intent_id",
            new_name="provider_payment_id",
        ),
        migrations.AddField(
            model_name="topuppurchase",
            name="provider",
            field=models.CharField(
                choices=[("RAZORPAY", "Razorpay"), ("CASHFREE", "Cashfree (history)")],
                default="CASHFREE",
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name="topuppurchase",
            name="provider",
            field=models.CharField(
                choices=[("RAZORPAY", "Razorpay"), ("CASHFREE", "Cashfree (history)")],
                default="RAZORPAY",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="topuppurchase",
            name="last_failure_reason",
            field=models.CharField(blank=True, default="", max_length=255),
            preserve_default=False,
        ),
    ]
