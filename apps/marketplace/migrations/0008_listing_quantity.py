from django.db import migrations, models


def sold_has_none_left(apps, schema_editor):
    apps.get_model('marketplace', 'Listing').objects.filter(status='sold').update(quantity=0)


class Migration(migrations.Migration):

    dependencies = [
        ('marketplace', '0007_remote_tasks'),
    ]

    operations = [
        migrations.AddField(
            model_name='listing',
            name='quantity',
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.RunPython(sold_has_none_left, migrations.RunPython.noop),
    ]
