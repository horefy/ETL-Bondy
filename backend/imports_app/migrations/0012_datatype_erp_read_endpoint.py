from django.db import migrations, models


def add_endpoint_column_if_missing(apps, schema_editor):
    table_name = "type_donnee"
    with schema_editor.connection.cursor() as cursor:
        existing_columns = {
            column.name
            for column in schema_editor.connection.introspection.get_table_description(
                cursor, table_name
            )
        }
    if "endpoint_erp_lecture" in existing_columns:
        return

    DataType = apps.get_model("imports_app", "DataType")
    field = models.CharField(
        max_length=500,
        db_column="endpoint_erp_lecture",
        default="",
        blank=True,
    )
    field.set_attributes_from_name("erp_read_endpoint")
    schema_editor.add_field(DataType, field)


class Migration(migrations.Migration):
    dependencies = [("imports_app", "0011_importsession_excluded_from_erp")]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunPython(
                    add_endpoint_column_if_missing,
                    migrations.RunPython.noop,
                ),
            ],
            state_operations=[
                migrations.AddField(
                    model_name="datatype",
                    name="erp_read_endpoint",
                    field=models.CharField(
                        blank=True,
                        db_column="endpoint_erp_lecture",
                        default="",
                        max_length=500,
                    ),
                ),
            ],
        ),
    ]
