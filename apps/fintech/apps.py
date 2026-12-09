from django.apps import AppConfig


class FintechConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.fintech'

    def ready(self):
        from .direct import sales  # noqa: F401  (registers the order source with the direct-payment engine)
