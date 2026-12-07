from django.db import migrations


def drop_group_chats(apps, schema_editor):
    """Only runs when migrations are reversed past 0004: group chats have no pair_key, which the old schema requires.
    It is a migration of its own, not a step of 0004, because PostgreSQL refuses to ALTER a table in the same transaction
    that deleted rows from it ("pending trigger events"): this way the delete is committed before 0004 is undone."""
    apps.get_model('chat', 'Conversation').objects.filter(kind='group').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('chat', '0004_group_chats'),
    ]

    operations = [
        migrations.RunPython(migrations.RunPython.noop, drop_group_chats),
    ]
