from django.db import migrations, models


def fill_user(apps, schema_editor):
    Report, Post = apps.get_model('posts', 'Report'), apps.get_model('posts', 'Post')
    author = Post.objects.filter(pk=models.OuterRef('post_id')).values('author_id')
    Report.objects.filter(user=None).update(user=models.Subquery(author))


class Migration(migrations.Migration):
    # On its own: Postgres refuses ALTER TABLE in the same transaction as an update with pending foreign key checks.
    dependencies = [('posts', '0004_reports_on_people_comments_messages')]
    operations = [migrations.RunPython(fill_user, migrations.RunPython.noop)]
