import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('notes', '0001_initial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='StandaloneCommand',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.CharField(max_length=128)),
                ('fingerprint', models.CharField(max_length=64)),
                ('action', models.CharField(max_length=64)),
                ('reason', models.CharField(blank=True, max_length=500)),
                ('root_model', models.CharField(blank=True, max_length=128)),
                ('root_id', models.CharField(blank=True, max_length=64)),
                ('before', models.JSONField(null=True)),
                ('after', models.JSONField(null=True)),
                ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ('folder', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='notes.folder')),
            ],
        ),
        migrations.CreateModel(
            name='StandaloneIdentity',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('model_label', models.CharField(max_length=128)),
                ('object_id', models.CharField(max_length=64)),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('model_label', 'object_id'), name='notes_local_identity_unique')],
            },
        ),
        migrations.AddConstraint(
            model_name='standalonecommand',
            constraint=models.UniqueConstraint(fields=('folder', 'actor', 'key'), name='notes_local_command_key'),
        ),
    ]
