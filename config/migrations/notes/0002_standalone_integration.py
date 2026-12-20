import django.db.models.deletion
import json
from django.conf import settings
from django.core.management.color import no_style
from django.db import migrations, models


def adopt_legacy_evidence(apps, schema_editor):
    """Keep old standalone retries and identity reservations live after upgrade."""
    connection = schema_editor.connection
    tables = set(connection.introspection.table_names())
    if 'work_history_operation' not in tables or 'notes_revision' not in tables:
        return

    Alias = connection.alias
    Command = apps.get_model('notes', 'StandaloneCommand')
    Identity = apps.get_model('notes', 'StandaloneIdentity')
    User = apps.get_model(*settings.AUTH_USER_MODEL.split('.'))
    Folder = apps.get_model('notes', 'Folder')
    user_ids = set(User.objects.using(Alias).values_list('pk', flat=True))
    folder_ids = set(Folder.objects.using(Alias).values_list('pk', flat=True))

    with connection.cursor() as cursor:
        q = connection.ops.quote_name
        cursor.execute(
            f'SELECT op.id, op.scope, op.actor_key, op.action, op.reason, op.key_digest, '
            f'op.fingerprint, rev.{q("before")}, rev.{q("after")} FROM '
            f'{q("work_history_operation")} op JOIN {q("notes_revision")} rev '
            f'ON rev.operation_id = op.id WHERE op.action LIKE %s',
            ['notes.%'],
        )
        receipts = cursor.fetchall()

    for operation_id, scope, actor_key, action, reason, key_digest, fingerprint, before, after in receipts:
        try:
            folder_id = int(scope.removeprefix('notes.folder:'))
            actor_id = int(actor_key.removeprefix('user:'))
        except (TypeError, ValueError):
            continue
        if (scope != f'notes.folder:{folder_id}' or actor_key != f'user:{actor_id}'
                or folder_id not in folder_ids or actor_id not in user_ids):
            continue
        if isinstance(before, str):
            before = json.loads(before)
        if isinstance(after, str):
            after = json.loads(after)
        snapshot = after or before
        root_model = 'notes.label' if action.endswith('_label') else 'notes.note'
        root_id = snapshot.get('id', '') if snapshot else ''
        Command.objects.using(Alias).get_or_create(
            folder_id=folder_id, actor_id=actor_id, action=action, key_digest=key_digest,
            defaults=dict(id=operation_id, fingerprint=fingerprint, reason=reason, root_model=root_model,
                          root_id=root_id, before=before, after=after,
                          legacy_operation_id=operation_id),
        )

    # Explicit historical primary keys do not advance PostgreSQL sequences.
    # Reset on both backends so new receipts share one collision-free ID space.
    with connection.cursor() as cursor:
        for statement in connection.ops.sequence_reset_sql(no_style(), [Command]):
            cursor.execute(statement)

    if 'work_history_change' in tables:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT DISTINCT object_model, object_id FROM work_history_change "
                "WHERE object_model IN ('notes.note', 'notes.notesection', 'notes.label', 'notes.notelabel')"
            )
            identities = cursor.fetchall()
        Identity.objects.using(Alias).bulk_create(
            [Identity(model_label=model_label, object_id=object_id)
             for model_label, object_id in identities],
            ignore_conflicts=True,
        )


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
                ('key_digest', models.CharField(max_length=64)),
                ('fingerprint', models.CharField(max_length=64)),
                ('action', models.CharField(max_length=64)),
                ('reason', models.CharField(blank=True, max_length=500)),
                ('root_model', models.CharField(blank=True, max_length=128)),
                ('root_id', models.CharField(blank=True, max_length=64)),
                ('before', models.JSONField(null=True)),
                ('after', models.JSONField(null=True)),
                ('legacy_operation_id', models.BigIntegerField(null=True, unique=True)),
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
            constraint=models.UniqueConstraint(fields=('folder', 'actor', 'action', 'key_digest'), name='notes_local_command_key'),
        ),
        migrations.RunPython(adopt_legacy_evidence, migrations.RunPython.noop),
    ]
