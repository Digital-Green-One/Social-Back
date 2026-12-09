from django.apps import AppConfig


class CreditsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.credits'

    def ready(self):
        from . import services  # noqa: F401  registers the top-up payment source and the platform's SMS-hook handler
