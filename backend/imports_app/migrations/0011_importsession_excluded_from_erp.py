from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("imports_app", "0010_processingexecution"),
    ]

    operations = [
        migrations.AddField(
            model_name="importsession",
            name="excluded_from_erp",
            field=models.BooleanField(default=False),
        ),
    ]
