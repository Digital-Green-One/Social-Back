from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('fintech', '0012_remove_wallet'),
    ]

    operations = [
        migrations.AddField(
            model_name='order',
            name='took_stock',
            field=models.BooleanField(default=False),
        ),
    ]
