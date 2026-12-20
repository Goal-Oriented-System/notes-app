from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('notes', '0002_standalone_integration'),
    ]

    operations = [
        migrations.AlterField(
            model_name='standalonecommand',
            name='folder',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='notes.folder'),
        ),
    ]
