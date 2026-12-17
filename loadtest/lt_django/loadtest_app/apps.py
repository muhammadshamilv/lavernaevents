from django.apps import AppConfig


class LoadtestAppConfig(AppConfig):
    name = "loadtest_app"
    label = "loadtest_app"

    def ready(self):
        import sms_mock

        sms_mock.install()
