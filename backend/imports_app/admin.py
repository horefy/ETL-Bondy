from django.contrib import admin
from .models import ImportRow, ImportSession, IntegrationLog
from .domain_models import (
    DataType, FieldMapping, GoogleAccount, GoogleSource, PortalUser,
    SourceTab, ValidationRule,
)


class ImportRowInline(admin.TabularInline):
    model = ImportRow
    extra = 0
    readonly_fields = ("row_number", "raw_data", "normalized_data", "status", "validation_message")


@admin.register(ImportSession)
class ImportSessionAdmin(admin.ModelAdmin):
    list_display = ("file_name", "department", "status", "total_rows", "created_at")
    list_filter = ("department", "status")
    search_fields = ("file_name",)
    inlines = [ImportRowInline]


@admin.register(IntegrationLog)
class IntegrationLogAdmin(admin.ModelAdmin):
    list_display = ("session", "row", "department", "target_table", "status", "created_at")
    list_filter = ("department", "status")


admin.site.register([GoogleSource, SourceTab, DataType, FieldMapping, ValidationRule])


@admin.register(PortalUser)
class PortalUserAdmin(admin.ModelAdmin):
    list_display = ("email", "last_name", "role")
    list_filter = ("role",)
    search_fields = ("email", "last_name")


@admin.register(GoogleAccount)
class GoogleAccountAdmin(admin.ModelAdmin):
    list_display = ("gmail_email", "auth_type", "status", "token_expires_at")
    list_filter = ("auth_type", "status")
    search_fields = ("gmail_email",)
    readonly_fields = (
        "gmail_email",
        "google_user_id",
        "encrypted_access_token",
        "encrypted_refresh_token",
        "token_expires_at",
    )
