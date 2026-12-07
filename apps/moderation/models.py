from django.conf import settings
from django.db import models


class ModerationLog(models.Model):
    """Audit trail of every action a staff member takes (survives deleted content)."""
    admin = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    action = models.CharField(max_length=40)
    target_type = models.CharField(max_length=20)
    target_id = models.BigIntegerField()
    target_label = models.CharField(max_length=200, blank=True)
    note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']


def log_action(admin, action, target_type, target_id, label='', note=''):
    return ModerationLog.objects.create(admin=admin, action=action, target_type=target_type, target_id=target_id,
                                        target_label=(label or '')[:200], note=(note or '')[:500])
