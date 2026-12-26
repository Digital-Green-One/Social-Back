from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('fintech', '0013_order_took_stock'),
    ]

    operations = [
        migrations.AddField(model_name='order', name='delivery_name', field=models.CharField(blank=True, max_length=80)),
        migrations.AddField(model_name='order', name='delivery_phone', field=models.CharField(blank=True, max_length=11)),
        migrations.AddField(model_name='order', name='delivery_address', field=models.CharField(blank=True, max_length=300)),
    ]
