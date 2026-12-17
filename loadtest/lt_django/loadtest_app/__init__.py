"""Load-test only: installs the Fast2SMS mock once Django is ready.

Listed in INSTALLED_APPS by loadtest_settings.py only, so it runs in every
process of a load-test run (gunicorn workers, Celery worker, manage.py) and
never in production.
"""
