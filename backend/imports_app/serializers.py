import re
from urllib.parse import quote

from rest_framework import serializers
from .domain_models import GoogleSourceType
from .models import ImportRow, ImportSession, IntegrationLog


class ImportRowSerializer(serializers.ModelSerializer):
    anomaly_columns = serializers.SerializerMethodField()

    def get_anomaly_columns(self, row):
        raw_columns = list((row.raw_data or {}).keys())
        message = row.validation_message or ""
        if not raw_columns or not message:
            return []
        if "doublon potentiel" in message.casefold():
            return raw_columns

        candidates = set(raw_columns)
        data_type = row.session.data_type
        if data_type:
            for mapping in data_type.mappings.filter(active=True):
                if mapping.target_field:
                    candidates.add(mapping.target_field)
        flagged = {
            column for column in candidates
            if re.search(rf"(?<![\w]){re.escape(str(column))}(?![\w])", message, re.IGNORECASE)
        }
        if data_type:
            flagged.update(
                mapping.source_column
                for mapping in data_type.mappings.filter(active=True)
                if mapping.target_field in flagged and mapping.source_column in raw_columns
            )
        # Some cross-field or general review rules do not name a single column.
        return [column for column in raw_columns if column in flagged] or raw_columns

    class Meta:
        model = ImportRow
        fields = ["id", "session", "row_number", "raw_data", "normalized_data", "status", "validation_message", "anomaly_columns", "updated_at"]
        read_only_fields = ["id", "updated_at"]


class ImportSessionSerializer(serializers.ModelSerializer):
    validated_rows = serializers.IntegerField(read_only=True)
    error_rows = serializers.IntegerField(read_only=True)
    review_rows = serializers.SerializerMethodField()
    google_url = serializers.SerializerMethodField()

    def get_review_rows(self, session):
        return session.review_rows

    def get_google_url(self, session):
        source = session.google_source
        if not source or source.source_type not in {
            GoogleSourceType.GOOGLE_SHEET,
            GoogleSourceType.DRIVE_FILE,
        }:
            return None

        file_id = source.google_file_id
        prefix = f"{source.source_type}:"
        if file_id.startswith(prefix):
            file_id = file_id[len(prefix):]
        encoded_id = quote(file_id, safe="")
        if source.source_type == GoogleSourceType.GOOGLE_SHEET:
            return f"https://docs.google.com/spreadsheets/d/{encoded_id}/edit"
        return f"https://drive.google.com/open?id={encoded_id}"

    class Meta:
        model = ImportSession
        fields = ["id", "file_name", "department", "status", "total_rows", "validated_rows", "error_rows", "review_rows", "created_at", "google_url"]
        read_only_fields = ["id", "status", "total_rows", "created_at"]


class IntegrationLogSerializer(serializers.ModelSerializer):
    row_number = serializers.IntegerField(source="row.row_number", read_only=True)

    class Meta:
        model = IntegrationLog
        fields = ["id", "created_at", "row_number", "target_table", "status", "erp_id", "message", "department"]
