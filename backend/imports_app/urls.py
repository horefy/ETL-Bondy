from django.urls import include, path
from rest_framework.routers import DefaultRouter
from .views import (
    ERPIntegrationView, ERPValidatedFilesView, ImportRowViewSet, ImportSessionViewSet, IntegrationLogViewSet,
    GoogleDriveSyncView, GoogleSheetsSyncView, GoogleGmailSyncView,
    GoogleSourcesView, GoogleDiscoveriesView, GoogleDriveFoldersView, GoogleAutoSyncView,
    ProcessingRunView, ProcessingHistoryView, ProcessingExecutionReportsView, FieldMappingsView,
    AIProviderConfigurationView,
)
from .erp_api import ERPConnectionStatusView, ERPQueueAcknowledgeView, ERPQueueView

router = DefaultRouter()
router.register("sessions", ImportSessionViewSet, basename="session")
router.register("rows", ImportRowViewSet, basename="row")
router.register("logs", IntegrationLogViewSet, basename="log")

urlpatterns = [
    path("", include(router.urls)),
    path("erp/<str:department>/eligible/", ERPValidatedFilesView.as_view(), name="erp-eligible-files"),
    path("erp/<str:department>/eligible/<int:session_id>/", ERPValidatedFilesView.as_view(), name="erp-exclude-file"),
    path("erp/<str:department>/queue/", ERPQueueView.as_view(), name="erp-queue"),
    path("erp/connection/", ERPConnectionStatusView.as_view(), name="erp-connection-status"),
    path("erp/<str:department>/queue/acknowledge/", ERPQueueAcknowledgeView.as_view(), name="erp-queue-acknowledge"),
    path("erp/<str:department>/validated-export/", ERPIntegrationView.as_view(), name="erp-validated-export"),
    path("erp/<str:department>/", ERPIntegrationView.as_view(), name="erp-integration"),
    path("google/sync/drive/", GoogleDriveSyncView.as_view(), name="google-drive-sync"),
    path("google/sync/sheets/", GoogleSheetsSyncView.as_view(), name="google-sheets-sync"),
    path("google/sync/gmail/", GoogleGmailSyncView.as_view(), name="google-gmail-sync"),
    path("google/sources/", GoogleSourcesView.as_view(), name="google-sources"),
    path("configuration/mappings/", FieldMappingsView.as_view(), name="field-mappings"),
    path("configuration/ai-provider/", AIProviderConfigurationView.as_view(), name="ai-provider-configuration"),
    path("google/discoveries/", GoogleDiscoveriesView.as_view(), name="google-discoveries"),
    path("google/drive/folders/", GoogleDriveFoldersView.as_view(), name="google-drive-folders"),
    path("google/auto-sync/", GoogleAutoSyncView.as_view(), name="google-auto-sync"),
    path("processing/run/", ProcessingRunView.as_view(), name="processing-run"),
    path("processing/history/", ProcessingHistoryView.as_view(), name="processing-history"),
    path("processing/reports/", ProcessingExecutionReportsView.as_view(), name="processing-reports"),
    path("processing/reports/<uuid:execution_id>/", ProcessingExecutionReportsView.as_view(), name="processing-report-detail"),
]
