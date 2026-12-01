import base64
import io
from io import StringIO
from types import SimpleNamespace
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from imports_app.domain_models import (
    AuthType,
    Control,
    DataType,
    FieldMapping,
    GoogleAccount,
    GoogleAccountStatus,
    GoogleSource,
    GoogleSourceType,
    ImportedRow,
    NormalizedData,
    NormalizedDataStatus,
    PortalUser,
    Processing,
    RuleSeverity,
    RuleType,
    SourceTab,
    SourceTriggerMode,
    ValidationRule,
    ValueType,
)
from imports_app.ai_service import (
    AIConfigurationError,
    AIServiceError,
    classify_spreadsheet,
    clean_spreadsheet_rows,
    get_gemini_api_key,
    require_gemini_configuration,
)
from imports_app.ingestion import (
    _google_sheet_has_unimported_tabs,
    auto_collect_and_process,
    _read_uploaded_sheet,
    _headers_and_rows,
    collect_configured_sources,
    discover_drive_folders,
    discover_google_files,
    ensure_generic_import_types,
    import_discovered_file,
    process_session,
)
from imports_app.google_service import (
    _decode,
    _encode,
    _google_request,
    download_drive_file,
    get_drive_file,
    list_drive_files,
    read_sheet_values,
)
from imports_app.erp_service import ERPConfigurationError
from imports_app.models import AIProviderConfiguration, ImportRow, ImportSession, ProcessingExecution
from openpyxl import Workbook, load_workbook


class GoogleIngestionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="operator@bondy.earth",
            email="operator@bondy.earth",
        )
        self.account = GoogleAccount.objects.create(
            gmail_email=self.user.email,
            google_user_id="google-operator-1",
            auth_type=AuthType.OAUTH,
            encrypted_access_token=base64.b64encode(b"access").decode("ascii"),
            encrypted_refresh_token=base64.b64encode(b"refresh").decode("ascii"),
            status=GoogleAccountStatus.ACTIVE,
        )
        self.portal_user = PortalUser.objects.create(
            last_name="Operator",
            email=self.user.email,
            role="ADMIN",
        )
        self.data_type = DataType.objects.create(
            code="GREEN_PLANTATION_TEST",
            name="Plantations Green",
            department="GREEN",
            erp_target_table="Plantations",
            erp_endpoint="/plantations",
            integration_order=1,
            active=True,
        )
        self.source = GoogleSource.objects.create(
            google_account=self.account,
            source_type=GoogleSourceType.DRIVE_FOLDER,
            google_file_id="bondy-drive-folder",
            source_name="Plantations",
            department="GREEN",
            trigger_mode=SourceTriggerMode.SCHEDULED,
            frequency_minutes=60,
            active=True,
        )
        self.tab = SourceTab.objects.create(
            google_source=self.source,
            data_type=self.data_type,
            tab_name="Data",
            header_row=1,
            active=True,
        )

    def test_google_tokens_are_encrypted_and_legacy_base64_is_readable(self):
        encrypted = _encode("sensitive-google-token")

        self.assertTrue(encrypted.startswith("enc1:"))
        self.assertNotIn("sensitive-google-token", encrypted)
        self.assertEqual(_decode(encrypted), "sensitive-google-token")
        self.assertEqual(_decode(base64.b64encode(b"legacy-token").decode("ascii")), "legacy-token")

    def test_drive_file_metadata_requests_include_shared_drive_support(self):
        with (
            patch("imports_app.google_service.get_valid_access_token", return_value="token"),
            patch("imports_app.google_service._google_request", return_value={"id": "shared-file"}) as request,
        ):
            result = get_drive_file(self.account, "shared-file")

        self.assertEqual(result, {"id": "shared-file"})
        self.assertEqual(request.call_args.args[2]["supportsAllDrives"], "true")
        self.assertIn("parents", request.call_args.args[2]["fields"])

    def test_drive_file_download_requests_include_shared_drive_support(self):
        with (
            patch("imports_app.google_service.get_valid_access_token", return_value="token"),
            patch("imports_app.google_service._google_binary_request", return_value=b"content") as request,
        ):
            result = download_drive_file(self.account, "shared-file")

        self.assertEqual(result, b"content")
        self.assertIn("supportsAllDrives=true", request.call_args.args[1])
        self.assertIn("alt=media", request.call_args.args[1])

    def test_google_sheet_range_is_url_encoded_before_request(self):
        range_name = "'📋 Audit Complet'!A1:ZZ15"
        with (
            patch("imports_app.google_service.get_valid_access_token", return_value="token"),
            patch("imports_app.google_service._google_request", return_value={"values": []}) as request,
        ):
            result = read_sheet_values(
                self.account,
                "spreadsheet/id with space",
                range_name,
            )

        self.assertEqual(result, {"values": []})
        request_url = request.call_args.args[1]
        self.assertNotIn(" ", request_url)
        self.assertNotIn("📋", request_url)
        self.assertIn(
            "/values/%27%F0%9F%93%8B%20Audit%20Complet%27%21A1%3AZZ15",
            request_url,
        )
        self.assertTrue(request_url.endswith("spreadsheet%2Fid%20with%20space/values/%27%F0%9F%93%8B%20Audit%20Complet%27%21A1%3AZZ15"))

    def test_google_request_handles_timeout_while_opening_response(self):
        with (
            patch("imports_app.google_service.request_module.urlopen", side_effect=TimeoutError),
            self.assertLogs("imports_app.google_service", level="ERROR") as logs,
        ):
            result = _google_request("token", "https://www.googleapis.com/drive/v3/files")

        self.assertIsNone(result)
        self.assertIn("Drive files.list", logs.output[0])

    def test_google_request_handles_timeout_while_reading_response(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.side_effect = TimeoutError
        with (
            patch("imports_app.google_service.request_module.urlopen", return_value=response),
            self.assertLogs("imports_app.google_service", level="ERROR") as logs,
        ):
            result = _google_request("token", "https://www.googleapis.com/drive/v3/files")

        self.assertIsNone(result)
        self.assertIn("Drive files.list", logs.output[0])

    def test_drive_listing_requests_compact_page_fields(self):
        with (
            patch("imports_app.google_service.get_valid_access_token", return_value="token"),
            patch("imports_app.google_service._google_request", return_value={"files": []}) as request,
        ):
            list_drive_files(
                self.account,
                page_size=100,
                include_shared_drives=True,
            )

        params = request.call_args.args[2]
        self.assertEqual(params["pageSize"], 100)
        self.assertIn("owners(emailAddress)", params["fields"])
        self.assertNotIn("webViewLink", params["fields"])
        self.assertIn("incompleteSearch", params["fields"])

    def test_collection_creates_linked_import_records_and_is_idempotent(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Data"
        sheet.append(["plant_code", "area"])
        sheet.append(["P-001", 12])
        content = io.BytesIO()
        workbook.save(content)
        workbook.close()
        files = {
            "files": [{
                "id": "excel-1",
                "name": "plantations.xlsx",
                "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "modifiedTime": "2026-11-26T00:00:00Z",
                "owners": [{"emailAddress": "operator@bondy.earth"}],
            }, {
                "id": "external-file",
                "name": "outside.xlsx",
                "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "owners": [{"emailAddress": "outside@example.com"}],
            }]
        }
        with (
            patch("imports_app.ingestion.list_drive_files", return_value=files),
            patch("imports_app.ingestion.download_drive_file", return_value=content.getvalue()),
        ):
            result = collect_configured_sources(self.user)
            duplicate_result = collect_configured_sources(self.user)

        self.assertEqual(result["sessions_created"], 1)
        self.assertEqual(result["errors"], 1)
        self.assertEqual(duplicate_result["sessions_created"], 0)
        session = ImportSession.objects.get()
        self.assertEqual(session.google_source, self.source)
        self.assertEqual(session.data_type, self.data_type)
        self.assertEqual(session.import_job.rows.count(), 1)
        self.assertEqual(session.rows.get().imported_row, session.import_job.rows.get())
        self.assertEqual(session.rows.get().raw_data["plant_code"], "P-001")

    def test_discovery_lists_bondy_drive_sheets_and_gmail_attachments(self):
        drive_result = {
            "files": [
                {
                    "id": "drive-excel",
                    "name": "plantations.xlsx",
                    "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    "owners": [{"emailAddress": "operator@bondy.earth"}],
                },
                {
                    "id": "google-sheet",
                    "name": "Suivi",
                    "mimeType": "application/vnd.google-apps.spreadsheet",
                    "owners": [{"emailAddress": "operator@bondy.earth"}],
                },
                {
                    "id": "legacy-excel",
                    "name": "ancien-format.xls",
                    "mimeType": "application/vnd.ms-excel",
                    "owners": [{"emailAddress": "operator@bondy.earth"}],
                },
                {
                    "id": "outside-file",
                    "name": "external.xlsx",
                    "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    "owners": [{"emailAddress": "outside@example.com"}],
                },
            ],
        }
        gmail_message = {
            "internalDate": "1795675200000",
            "payload": {
                "headers": [{"name": "From", "value": "Bondy <operator@bondy.earth>"}],
                "parts": [{
                    "filename": "rapport.xlsx",
                    "body": {"attachmentId": "attachment-1"},
                }],
            },
        }
        with (
            patch("imports_app.ingestion.list_drive_files", return_value=drive_result) as list_drive,
            patch(
                "imports_app.ingestion.get_spreadsheet_metadata",
                return_value={"sheets": [{"properties": {"title": "Data"}}]},
            ) as get_metadata,
            patch(
                "imports_app.ingestion.list_gmail_messages",
                return_value={"messages": [{"id": "message-1"}]},
            ),
            patch("imports_app.ingestion.get_gmail_message", return_value=gmail_message),
        ):
            discovery = discover_google_files(self.account)
        files = discovery["files"]

        self.assertEqual(
            {(item["name"], item["kind"]) for item in files},
            {
                ("plantations.xlsx", GoogleSourceType.DRIVE_FILE),
                ("Suivi", GoogleSourceType.GOOGLE_SHEET),
                ("ancien-format.xls", GoogleSourceType.DRIVE_FILE),
                ("rapport.xlsx", GoogleSourceType.GMAIL_ATTACHMENT),
            },
        )
        sheet = next(item for item in files if item["kind"] == GoogleSourceType.GOOGLE_SHEET)
        self.assertEqual(sheet["tab_name"], "")
        get_metadata.assert_not_called()
        self.assertFalse(any(item["name"] == "external.xlsx" for item in files))
        self.assertEqual(discovery["warnings"], [])
        drive_query = list_drive.call_args.kwargs["query"]
        self.assertIn("trashed = false", drive_query)
        self.assertIn("mimeType = 'application/vnd.google-apps.spreadsheet'", drive_query)
        self.assertIn("name contains '.xlsx'", drive_query)
        self.assertTrue(list_drive.call_args.kwargs["include_shared_drives"])

    def test_discovery_keeps_drive_files_when_gmail_is_unavailable(self):
        drive_result = {
            "files": [{
                "id": "drive-excel",
                "name": "plantations.xlsx",
                "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "owners": [{"emailAddress": "operator@bondy.earth"}],
            }],
        }
        with (
            patch("imports_app.ingestion.list_drive_files", return_value=drive_result),
            patch("imports_app.ingestion.list_gmail_messages", return_value=None),
        ):
            discovery = discover_google_files(self.account)

        self.assertEqual(len(discovery["files"]), 1)
        self.assertTrue(any("Gmail n'a pas répondu" in warning for warning in discovery["warnings"]))

    def test_discovery_keeps_gmail_files_when_drive_is_unavailable(self):
        gmail_message = {
            "internalDate": "1795675200000",
            "payload": {
                "headers": [{"name": "From", "value": "operator@bondy.earth"}],
                "parts": [{
                    "filename": "rapport.xls",
                    "body": {"attachmentId": "attachment-1"},
                }],
            },
        }
        with (
            patch("imports_app.ingestion.list_drive_files", return_value=None),
            patch(
                "imports_app.ingestion.list_gmail_messages",
                return_value={"messages": [{"id": "message-1"}]},
            ),
            patch("imports_app.ingestion.get_gmail_message", return_value=gmail_message),
        ):
            discovery = discover_google_files(self.account)

        self.assertEqual(len(discovery["files"]), 1)
        self.assertEqual(discovery["files"][0]["kind"], GoogleSourceType.GMAIL_ATTACHMENT)
        self.assertTrue(any("Drive/Sheets n'a pas répondu" in warning for warning in discovery["warnings"]))

    def test_drive_folder_catalog_includes_nested_folders_and_spreadsheets(self):
        folders_response = {
            "files": [
                {
                    "id": "folder-root",
                    "name": "Données",
                    "mimeType": "application/vnd.google-apps.folder",
                    "owners": [{"emailAddress": "operator@bondy.earth"}],
                },
                {
                    "id": "folder-child",
                    "name": "2026",
                    "mimeType": "application/vnd.google-apps.folder",
                    "parents": ["folder-root"],
                    "owners": [{"emailAddress": "operator@bondy.earth"}],
                },
            ],
        }
        files_response = {
            "files": [{
                "id": "sheet-1",
                "name": "Plantations",
                "mimeType": "application/vnd.google-apps.spreadsheet",
                "parents": ["folder-child"],
                "owners": [{"emailAddress": "operator@bondy.earth"}],
            }],
        }

        with patch(
            "imports_app.ingestion.list_drive_files",
            side_effect=[folders_response, files_response],
        ) as list_drive:
            catalog = discover_drive_folders(self.account)

        self.assertEqual(len(catalog["folders"]), 2)
        child_folder = next(folder for folder in catalog["folders"] if folder["id"] == "folder-child")
        self.assertEqual(child_folder["parent_id"], "folder-root")
        self.assertEqual(catalog["files"][0]["parent_id"], "folder-child")
        self.assertEqual(catalog["files"][0]["kind"], GoogleSourceType.GOOGLE_SHEET)
        self.assertEqual(list_drive.call_count, 2)
        self.assertEqual([call.kwargs["page_size"] for call in list_drive.call_args_list], [100, 100])

    def test_drive_folder_catalog_returns_warning_when_request_times_out(self):
        with patch("imports_app.ingestion.list_drive_files", return_value=None):
            catalog = discover_drive_folders(self.account)

        self.assertEqual(catalog["folders"], [])
        self.assertEqual(catalog["files"], [])
        self.assertTrue(any("requête a expiré" in warning for warning in catalog["warnings"]))

    def test_drive_folder_catalog_warns_when_search_is_incomplete(self):
        incomplete_page = {"files": [], "incompleteSearch": True}
        with patch(
            "imports_app.ingestion.list_drive_files",
            side_effect=[incomplete_page, incomplete_page],
        ):
            catalog = discover_drive_folders(self.account)

        self.assertEqual(len(catalog["warnings"]), 1)
        self.assertIn("recherche de cette page est incomplète", catalog["warnings"][0])

    def test_legacy_xls_reader_uses_selected_header_row(self):
        sheet = SimpleNamespace(
            nrows=4,
            ncols=2,
            cell_value=lambda row, col: [
                ["Titre", ""],
                ["plant_code", "area"],
                ["P-003", 5],
                ["P-004", 7],
            ][row][col],
        )
        workbook = SimpleNamespace(
            sheet_names=lambda: ["Data"],
            sheet_by_name=lambda name: sheet,
            release_resources=lambda: None,
        )
        tab = SimpleNamespace(tab_name="Data", header_row=2)
        with patch("imports_app.ingestion.xlrd.open_workbook", return_value=workbook):
            headers, rows = _read_uploaded_sheet(b"legacy xls", ".xls", tab)

        self.assertEqual(headers, ["plant_code", "area"])
        self.assertEqual(rows, [
            {"plant_code": "P-003", "area": 5},
            {"plant_code": "P-004", "area": 7},
        ])

    def test_discovered_drive_file_imports_using_selected_data_type(self):
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = "Plantations"
        worksheet.append(["plant_code", "area"])
        worksheet.append(["P-009", 8])
        content = io.BytesIO()
        workbook.save(content)
        workbook.close()
        metadata = {
            "name": "plantations.xlsx",
            "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "owners": [{"emailAddress": "operator@bondy.earth"}],
        }
        with (
            patch("imports_app.ingestion.get_drive_file", return_value=metadata),
            patch("imports_app.ingestion.download_drive_file", return_value=content.getvalue()),
        ):
            result = import_discovered_file(
                self.user,
                self.account,
                "drive-file-9",
                GoogleSourceType.DRIVE_FILE,
                self.data_type,
            )

        self.assertEqual(result["outcome"], "imported")
        session = ImportSession.objects.get()
        self.assertEqual(session.file_name, "plantations.xlsx")
        self.assertEqual(session.data_type, self.data_type)
        self.assertEqual(session.rows.get().raw_data["plant_code"], "P-009")
        self.assertEqual(session.google_source.source_type, GoogleSourceType.DRIVE_FILE)
        with (
            patch("imports_app.ingestion.get_drive_file", return_value=metadata),
            patch("imports_app.ingestion.download_drive_file", return_value=content.getvalue()),
        ):
            scheduled = collect_configured_sources(
                self.user, GoogleSourceType.DRIVE_FILE
            )
        self.assertEqual(scheduled["sources_checked"], 1)
        self.assertEqual(scheduled["sessions_created"], 0)
        self.assertEqual(scheduled["errors"], 0)

    def test_gemini_classification_accepts_only_known_data_types(self):
        with patch(
            "imports_app.ai_service._generate_json",
            return_value={
                "data_type_code": self.data_type.code,
                "confidence": 0.94,
                "reason": "Colonnes métier compatibles.",
            },
        ):
            result = classify_spreadsheet(
                "plantations.xlsx",
                ["plant_code", "area"],
                [{"plant_code": "P-001", "area": 4}],
                [{"code": self.data_type.code}],
            )
        self.assertEqual(result["data_type_code"], self.data_type.code)
        self.assertEqual(result["confidence"], 0.94)

        with patch(
            "imports_app.ai_service._generate_json",
            return_value={"data_type_code": "UNKNOWN", "confidence": 0.99},
        ):
            with self.assertRaises(AIServiceError):
                classify_spreadsheet("x.xlsx", [], [], [{"code": self.data_type.code}])

    def test_gemini_configuration_requires_api_key_without_printing_it(self):
        with patch.dict("os.environ", {"GEMINI_API_KEY": ""}):
            with self.assertRaisesRegex(AIConfigurationError, "Aucune clé API d'un fournisseur IA"):
                require_gemini_configuration()

    def test_gemini_key_configuration_api_encrypts_key_and_never_returns_it(self):
        client = APIClient()
        client.force_authenticate(user=self.user)
        secret = "test-gemini-api-key"

        response = client.post(
            "/api/configuration/ai-provider/",
            {"api_key": secret},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(secret, response.content.decode("utf-8"))
        stored = AIProviderConfiguration.objects.get(provider="gemini")
        self.assertNotEqual(stored.encrypted_api_key, secret)
        self.assertEqual(get_gemini_api_key(), secret)
        self.assertTrue(response.json()["configured"])
        self.assertTrue(response.json()["key_saved"])

        status_response = client.get("/api/configuration/ai-provider/")
        self.assertEqual(status_response.status_code, 200)
        self.assertNotIn(secret, status_response.content.decode("utf-8"))
        self.assertEqual(status_response.json()["source"], "configuration")

    def test_multiple_ai_provider_keys_can_be_configured_and_one_is_active(self):
        client = APIClient()
        client.force_authenticate(user=self.user)

        gemini = client.post(
            "/api/configuration/ai-provider/",
            {"provider": "gemini", "api_key": "gemini-secret", "model": "gemini-2.5-flash"},
            format="json",
        )
        openai = client.post(
            "/api/configuration/ai-provider/",
            {"provider": "openai", "api_key": "openai-secret", "model": "gpt-4o-mini"},
            format="json",
        )

        self.assertEqual(gemini.status_code, 200)
        self.assertEqual(openai.status_code, 200)
        self.assertEqual(openai.json()["provider"], "openai")
        configurations = AIProviderConfiguration.objects.order_by("provider")
        self.assertEqual(configurations.count(), 2)
        self.assertEqual(configurations.get(provider="gemini").active, False)
        self.assertEqual(configurations.get(provider="openai").active, True)
        self.assertIn("openai", openai.content.decode("utf-8"))

    def test_gemini_key_configuration_is_admin_only_and_can_be_removed(self):
        client = APIClient()
        client.force_authenticate(user=self.user)
        AIProviderConfiguration.objects.create(
            provider="gemini",
            encrypted_api_key="stored-key",
        )

        self.portal_user.role = "OPERATEUR"
        self.portal_user.save(update_fields=["role"])
        denied = client.get("/api/configuration/ai-provider/")
        self.assertEqual(denied.status_code, 403)

        self.portal_user.role = "ADMIN"
        self.portal_user.save(update_fields=["role"])
        with patch.dict("os.environ", {"GEMINI_API_KEY": ""}):
            removed = client.delete("/api/configuration/ai-provider/")

        self.assertEqual(removed.status_code, 200)
        self.assertFalse(removed.json()["configured"])
        self.assertFalse(AIProviderConfiguration.objects.filter(provider="gemini").exists())

    def test_auto_sync_endpoint_requires_explicit_file_selection(self):
        client = APIClient()
        client.force_authenticate(user=self.user)

        with patch("imports_app.views.auto_collect_and_process") as collect:
            response = client.post("/api/google/auto-sync/", {}, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertIn("Sélectionnez au moins un fichier", response.json()["detail"])
        collect.assert_not_called()

    def test_auto_sync_endpoint_rejects_empty_file_selection(self):
        client = APIClient()
        client.force_authenticate(user=self.user)

        with patch("imports_app.views.auto_collect_and_process") as collect:
            response = client.post(
                "/api/google/auto-sync/",
                {"selected_files": []},
                format="json",
            )

        self.assertEqual(response.status_code, 400)
        collect.assert_not_called()

    def test_auto_sync_endpoint_passes_selected_drive_files(self):
        client = APIClient()
        client.force_authenticate(user=self.user)
        selected_files = [{
            "id": "sheet-1",
            "name": "Plantations",
            "kind": GoogleSourceType.GOOGLE_SHEET,
        }]
        with patch("imports_app.views.auto_collect_and_process", return_value={"outcome": "imported"}) as collect:
            response = client.post(
                "/api/google/auto-sync/",
                {"selected_files": selected_files},
                format="json",
            )

        self.assertEqual(response.status_code, 200)
        report = response.data["execution_report"]
        self.assertEqual(report["department"], "GREEN")
        self.assertEqual(report["summary"]["files_selected"], 1)
        self.assertEqual(ProcessingExecution.objects.count(), 1)
        collect.assert_called_once_with(
            self.user,
            selected_files=selected_files,
            selected_file_types=[],
        )

    def test_processing_execution_reports_are_department_scoped_and_exportable(self):
        execution = ProcessingExecution.objects.create(
            department="REFORESTATION",
            status=ProcessingExecution.ExecutionStatus.NEEDS_REVIEW,
            source_files=[{"id": "sheet-1", "name": "Plantations", "kind": "GOOGLE_SHEET"}],
            summary={"files_scanned": 1, "rows_processed": 1},
            details=[{
                "session_id": 45,
                "file_name": "Plantations",
                "anomalies": [{
                    "row_number": 2,
                    "status": "REJECTED",
                    "columns": ["area"],
                    "message": "area est obligatoire",
                    "raw_data": {"plant_code": "P-001"},
                    "normalized_data": {},
                    "erp_references": [],
                }],
            }],
            warnings=[],
            started_at=timezone.now(),
            completed_at=timezone.now(),
            created_by=self.user,
        )
        client = APIClient()
        client.force_authenticate(user=self.user)

        green_reports = client.get("/api/processing/reports/?department=GREEN")
        blue_reports = client.get("/api/processing/reports/?department=BLUE")
        anomalies = client.get(
            f"/api/processing/reports/{execution.pk}/?export=anomalies"
        )

        self.assertEqual(green_reports.status_code, 200)
        self.assertEqual(len(green_reports.data["reports"]), 1)
        self.assertEqual(blue_reports.data["reports"], [])
        self.assertEqual(anomalies.status_code, 200)
        anomaly_csv = anomalies.content.decode("utf-8")
        self.assertIn("area est obligatoire", anomaly_csv)
        self.assertIn("row_number", anomaly_csv)
        full_report = client.get(f"/api/processing/reports/{execution.pk}/")
        self.assertEqual(full_report.status_code, 200)
        self.assertEqual(full_report.data["details"][0]["anomalies"][0]["columns"], ["area"])
        csv_report = client.get(f"/api/processing/reports/{execution.pk}/?export=csv")
        self.assertEqual(csv_report.status_code, 200)
        self.assertIn("counters", csv_report.content.decode("utf-8"))

    def test_import_history_includes_google_sheets_source_link(self):
        sheet_source = GoogleSource.objects.create(
            google_account=self.account,
            source_type=GoogleSourceType.GOOGLE_SHEET,
            google_file_id="GOOGLE_SHEET:sheet-id/with space",
            source_name="Suivi plantations",
            department="GREEN",
            trigger_mode=SourceTriggerMode.SCHEDULED,
            frequency_minutes=30,
            active=True,
        )
        ImportSession.objects.create(
            file_name="Suivi plantations",
            google_source=sheet_source,
            data_type=self.data_type,
            department="REFORESTATION",
            status="IN_REVIEW",
            total_rows=1,
            created_by=self.user,
        )
        client = APIClient()
        client.force_authenticate(user=self.user)

        response = client.get("/api/sessions/?department=GREEN")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["results"][0]["google_url"],
            "https://docs.google.com/spreadsheets/d/sheet-id%2Fwith%20space/edit",
        )
        processing_history = client.get("/api/processing/history/?department=GREEN")
        self.assertEqual(processing_history.status_code, 200)
        self.assertEqual(
            processing_history.data["history"][0]["google_url"],
            "https://docs.google.com/spreadsheets/d/sheet-id%2Fwith%20space/edit",
        )

    def test_google_sheet_import_reads_all_rows_up_to_supported_limit(self):
        values = [["plant_code", "area"]]
        values.extend(
            [[f"P-{row_number:03}", row_number] for row_number in range(1, 26)]
        )
        metadata = {
            "name": "Plantations",
            "mimeType": "application/vnd.google-apps.spreadsheet",
            "owners": [{"emailAddress": "operator@bondy.earth"}],
        }
        with (
            patch("imports_app.ingestion.get_drive_file", return_value=metadata),
            patch(
                "imports_app.ingestion.get_spreadsheet_metadata",
                return_value={"sheets": [{"properties": {"title": "Data"}}]},
            ),
            patch(
                "imports_app.ingestion.read_sheet_values",
                return_value={"values": values},
            ) as read_sheet,
        ):
            result = import_discovered_file(
                self.user,
                self.account,
                "multirow-sheet",
                GoogleSourceType.GOOGLE_SHEET,
                self.data_type,
            )

        self.assertEqual(result["outcome"], "imported")
        session = ImportSession.objects.get()
        self.assertEqual(session.rows.count(), 25)
        self.assertEqual(session.rows.order_by("-row_number").first().raw_data["plant_code"], "P-025")
        self.assertIn("1:10002", read_sheet.call_args.args[2])

    def test_google_sheet_reprocessing_keeps_each_tab_header_row(self):
        source = GoogleSource.objects.create(
            google_account=self.account,
            source_type=GoogleSourceType.GOOGLE_SHEET,
            google_file_id="GOOGLE_SHEET:multi-header-sheet",
            source_name="Multi header",
            department="GREEN",
            trigger_mode=SourceTriggerMode.SCHEDULED,
            frequency_minutes=60,
            active=True,
        )
        SourceTab.objects.create(
            google_source=source,
            data_type=self.data_type,
            tab_name="Résumé",
            header_row=1,
            active=True,
        )
        SourceTab.objects.create(
            google_source=source,
            data_type=self.data_type,
            tab_name="Détails",
            header_row=3,
            active=True,
        )
        metadata = {
            "name": "Multi header",
            "mimeType": "application/vnd.google-apps.spreadsheet",
            "owners": [{"emailAddress": self.user.email}],
        }

        def sheet_values(_account, _file_id, range_name):
            if "Résumé" in range_name:
                return {"values": [["code"], ["R-1"]]}
            return {"values": [["code"], ["D-1"]]}

        with (
            patch("imports_app.ingestion.get_drive_file", return_value=metadata),
            patch(
                "imports_app.ingestion.get_spreadsheet_metadata",
                return_value={"sheets": [
                    {"properties": {"title": "Résumé", "index": 0}},
                    {"properties": {"title": "Détails", "index": 1}},
                ]},
            ),
            patch("imports_app.ingestion.read_sheet_values", side_effect=sheet_values) as read_sheet,
        ):
            result = import_discovered_file(
                self.user,
                self.account,
                "multi-header-sheet",
                GoogleSourceType.GOOGLE_SHEET,
                self.data_type,
            )

        self.assertEqual(result["sheets_scanned"], 2)
        self.assertEqual(result["rows_scanned"], 2)
        self.assertEqual(source.tabs.get(tab_name="Détails").header_row, 3)
        details_session = ImportSession.objects.get(file_name__endswith="— Détails")
        self.assertEqual(details_session.rows.get().row_number, 4)
        ranges = [call.args[2] for call in read_sheet.call_args_list]
        self.assertTrue(any("'Détails'!3:" in item for item in ranges))

    def test_google_sheet_detects_grouped_title_row_and_uses_actual_headers(self):
        source = GoogleSource.objects.create(
            google_account=self.account,
            source_type=GoogleSourceType.GOOGLE_SHEET,
            google_file_id="GOOGLE_SHEET:grouped-header-sheet",
            source_name="Audit",
            department="GREEN",
            trigger_mode=SourceTriggerMode.SCHEDULED,
            frequency_minutes=60,
            active=True,
        )
        metadata = {
            "name": "Audit",
            "mimeType": "application/vnd.google-apps.spreadsheet",
            "owners": [{"emailAddress": self.user.email}],
        }
        values = [
            ["PARCELLE", "", "", "", "FRUITIERS"],
            ["Source", "Campagne", "Commune", "Paysan", "Agrumes"],
            ["Journal", "2024", "Commune A", "Paysan A", 5],
            ["Journal", "2024", "Commune B", "Paysan B", 3],
        ]
        with (
            patch("imports_app.ingestion.get_drive_file", return_value=metadata),
            patch(
                "imports_app.ingestion.get_spreadsheet_metadata",
                return_value={"sheets": [
                    {"properties": {"title": "Audit", "index": 0}},
                ]},
            ),
            patch(
                "imports_app.ingestion.read_sheet_values",
                return_value={"values": values},
            ),
        ):
            result = import_discovered_file(
                self.user,
                self.account,
                "grouped-header-sheet",
                GoogleSourceType.GOOGLE_SHEET,
                self.data_type,
            )

        self.assertEqual(result["rows_scanned"], 2)
        tab = source.tabs.get(tab_name="Audit")
        self.assertEqual(tab.header_row, 2)
        session = ImportSession.objects.get(file_name__endswith="— Audit")
        self.assertEqual(session.rows.count(), 2)
        self.assertEqual(session.rows.order_by("row_number").first().row_number, 3)
        self.assertEqual(
            session.rows.order_by("row_number").first().raw_data["Commune"],
            "Commune A",
        )

    def test_google_sheet_reprocessing_reuses_legacy_unprefixed_source(self):
        source = GoogleSource.objects.create(
            google_account=self.account,
            source_type=GoogleSourceType.GOOGLE_SHEET,
            google_file_id="legacy-sheet-id",
            source_name="Feuille existante",
            department="GREEN",
            trigger_mode=SourceTriggerMode.SCHEDULED,
            frequency_minutes=60,
            active=True,
        )
        SourceTab.objects.create(
            google_source=source,
            data_type=self.data_type,
            tab_name="Plantations",
            header_row=1,
            active=True,
        )
        metadata = {
            "name": "Feuille existante",
            "mimeType": "application/vnd.google-apps.spreadsheet",
            "owners": [{"emailAddress": self.user.email}],
        }
        with (
            patch("imports_app.ingestion.get_drive_file", return_value=metadata),
            patch(
                "imports_app.ingestion.get_spreadsheet_metadata",
                return_value={"sheets": [{"properties": {"title": "Plantations", "index": 0}}]},
            ),
            patch(
                "imports_app.ingestion.read_sheet_values",
                return_value={"values": [["plant_code", "area"], ["P-101", 12]]},
            ),
        ):
            result = import_discovered_file(
                self.user,
                self.account,
                "legacy-sheet-id",
                GoogleSourceType.GOOGLE_SHEET,
                self.data_type,
            )

        with (
            patch("imports_app.ingestion.get_drive_file", return_value=metadata),
            patch(
                "imports_app.ingestion.get_spreadsheet_metadata",
                return_value={"sheets": [{"properties": {"title": "Plantations", "index": 0}}]},
            ),
            patch(
                "imports_app.ingestion.read_sheet_values",
                return_value={"values": [["plant_code", "area"], ["P-101", 12]]},
            ),
        ):
            repeated = import_discovered_file(
                self.user,
                self.account,
                f"{GoogleSourceType.GOOGLE_SHEET}:legacy-sheet-id",
                GoogleSourceType.GOOGLE_SHEET,
                self.data_type,
            )

        self.assertEqual(result["sheets_scanned"], 1)
        self.assertEqual(result["rows_scanned"], 1)
        self.assertEqual(repeated["sheets_scanned"], 1)
        self.assertEqual(repeated["sessions_created"], 0)
        self.assertEqual(GoogleSource.objects.filter(google_file_id="legacy-sheet-id").count(), 1)
        imported = ImportSession.objects.get()
        self.assertEqual(imported.google_source_id, source.pk)
        self.assertEqual(imported.rows.get().raw_data["plant_code"], "P-101")

    def test_scheduled_sync_processes_configured_sources_and_sends_valid_rows(self):
        session = ImportSession.objects.create(
            file_name="Plantations — Data",
            google_source=self.source,
            data_type=self.data_type,
            department="REFORESTATION",
            total_rows=1,
        )
        ImportRow.objects.create(
            session=session,
            row_number=2,
            raw_data={"plant_code": "P-101"},
        )

        def validate_pending_rows(current_session):
            current_session.rows.update(status=ImportRow.RowStatus.VALIDATED)
            return {
                "rows_processed": 1,
                "rows_in_error": 0,
                "rows_for_review": 0,
            }

        with (
            patch(
                "imports_app.management.commands.sync_google_sources.collect_configured_sources",
                return_value={
                    "sources_checked": 1,
                    "sessions_created": 1,
                    "errors": 0,
                    "outcome": "imported",
                    "detail": "Collecte terminée.",
                },
            ) as collect,
            patch(
                "imports_app.management.commands.sync_google_sources.process_session",
                side_effect=validate_pending_rows,
            ) as process,
            patch(
                "imports_app.management.commands.sync_google_sources.validate_erp_configuration",
            ) as validate_erp,
            patch(
                "imports_app.management.commands.sync_google_sources.deliver_validated_rows",
                return_value={
                    "rows_processed": 1,
                    "sent": 1,
                    "errors": 0,
                    "warnings": [],
                },
            ) as deliver,
            patch("imports_app.ingestion.require_gemini_configuration") as require_gemini,
        ):
            output = StringIO()
            call_command("sync_google_sources", stdout=output)

        collect.assert_called_once_with(self.user, only_due=True)
        process.assert_called_once()
        validate_erp.assert_called_once_with()
        delivered_sessions = deliver.call_args.args[0]
        self.assertEqual([item.pk for item in delivered_sessions], [session.pk])
        require_gemini.assert_not_called()
        self.assertIn("1 ligne(s) envoyée(s) à l’ERP", output.getvalue())

    def test_unchanged_google_sheet_is_rechecked_when_a_tab_was_never_imported(self):
        source = GoogleSource.objects.create(
            google_account=self.account,
            source_type=GoogleSourceType.GOOGLE_SHEET,
            google_file_id="legacy-two-tab-sheet",
            source_name="Audit",
            department="GREEN",
            trigger_mode=SourceTriggerMode.SCHEDULED,
            frequency_minutes=60,
            active=True,
        )
        SourceTab.objects.create(
            google_source=source,
            data_type=self.data_type,
            tab_name="Audit complet",
            header_row=1,
            active=True,
        )
        metadata = {"sheets": [
            {"properties": {"title": "Audit complet"}},
            {"properties": {"title": "Audit terrain"}},
        ]}
        with patch("imports_app.ingestion.get_spreadsheet_metadata", return_value=metadata):
            self.assertTrue(_google_sheet_has_unimported_tabs(
                self.account, source.google_file_id, source
            ))
            SourceTab.objects.create(
                google_source=source,
                data_type=self.data_type,
                tab_name="Audit terrain",
                header_row=1,
                active=True,
            )
            self.assertFalse(_google_sheet_has_unimported_tabs(
                self.account, source.google_file_id, source
            ))

    def test_sheet_reader_rejects_duplicate_headers_and_preserves_unlabeled_data_columns(self):
        with self.assertRaisesMessage(ValueError, "en-têtes de colonnes doivent être uniques"):
            _headers_and_rows([["code", "code"], ["A", "B"]], 1)

        headers, rows = _headers_and_rows(
            [["code", "", "area"], ["A", "extra-1", 5], ["B", "extra-2", 7]],
            1,
        )

        self.assertEqual(headers, ["code", "__unmapped_column_2", "area"])
        self.assertEqual(rows, [
            {"code": "A", "__unmapped_column_2": "extra-1", "area": 5},
            {"code": "B", "__unmapped_column_2": "extra-2", "area": 7},
        ])

    def test_green_execution_report_can_dismiss_file_from_review_list(self):
        execution = ProcessingExecution.objects.create(
            department="REFORESTATION",
            status=ProcessingExecution.ExecutionStatus.NEEDS_REVIEW,
            source_files=[{"id": "sheet-1", "name": "Plantations", "kind": "GOOGLE_SHEET"}],
            summary={"files_scanned": 1, "rows_processed": 1},
            details=[{
                "session_id": 45,
                "file_name": "Plantations",
                "error_rows": 1,
                "review_rows": 0,
                "anomalies": [{"row_number": 2, "message": "Surface invalide"}],
            }],
            warnings=[],
            started_at=timezone.now(),
            completed_at=timezone.now(),
            created_by=self.user,
        )
        client = APIClient()
        client.force_authenticate(user=self.user)

        response = client.patch(
            f"/api/processing/reports/{execution.pk}/",
            {"session_id": 45},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        execution.refresh_from_db()
        self.assertTrue(execution.details[0]["review_dismissed"])
        self.assertEqual(execution.source_files[0]["id"], "sheet-1")
        report_response = client.get(f"/api/processing/reports/{execution.pk}/")
        self.assertTrue(report_response.data["details"][0]["review_dismissed"])

    def test_blue_execution_report_cannot_dismiss_review_file(self):
        execution = ProcessingExecution.objects.create(
            department="MANGROVE",
            status=ProcessingExecution.ExecutionStatus.NEEDS_REVIEW,
            source_files=[],
            summary={},
            details=[{
                "session_id": 45,
                "file_name": "Plantations",
                "error_rows": 1,
                "review_rows": 0,
                "anomalies": [],
            }],
            warnings=[],
            started_at=timezone.now(),
            completed_at=timezone.now(),
            created_by=self.user,
        )
        client = APIClient()
        client.force_authenticate(user=self.user)

        response = client.patch(
            f"/api/processing/reports/{execution.pk}/",
            {"session_id": 45},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        execution.refresh_from_db()
        self.assertNotIn("review_dismissed", execution.details[0])

    def test_unconfigured_erp_attempt_is_archived_as_failed_execution(self):
        client = APIClient()
        client.force_authenticate(user=self.user)

        response = client.post("/api/erp/reforestation/")

        self.assertEqual(response.status_code, 503)
        self.assertIn("execution_report", response.data)
        self.assertEqual(
            response.data["execution_report"]["summary"]["erp_status"],
            "NOT_CONFIGURED",
        )
        self.assertEqual(
            response.data["execution_report"]["summary"]["execution_type"],
            "ERP_INTEGRATION",
        )

    def test_green_validated_export_contains_only_conforming_rows(self):
        green_session = ImportSession.objects.create(
            file_name="Plantations Green.xlsx",
            department="REFORESTATION",
            status="IN_REVIEW",
            total_rows=2,
            created_by=self.user,
        )
        ImportRow.objects.create(
            session=green_session,
            row_number=2,
            raw_data={"nom": "Ligne valide brute"},
            normalized_data={"plant_code": "P-001", "area": 4.5},
            status=ImportRow.RowStatus.VALIDATED,
        )
        ImportRow.objects.create(
            session=green_session,
            row_number=3,
            raw_data={"nom": "Ligne rejetée"},
            normalized_data={"plant_code": "P-002"},
            status=ImportRow.RowStatus.REJECTED,
        )
        blue_session = ImportSession.objects.create(
            file_name="Plantations Blue.xlsx",
            department="MANGROVE",
            status="VALIDATED",
            total_rows=1,
            created_by=self.user,
        )
        ImportRow.objects.create(
            session=blue_session,
            row_number=2,
            raw_data={"plant_code": "BLUE-001"},
            normalized_data={"plant_code": "BLUE-001"},
            status=ImportRow.RowStatus.VALIDATED,
        )
        client = APIClient()
        client.force_authenticate(user=self.user)

        response = client.get("/api/erp/reforestation/validated-export/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            response["Content-Type"],
        )
        workbook = load_workbook(io.BytesIO(response.content), read_only=True, data_only=True)
        self.assertEqual(workbook.sheetnames, ["Plantations Green.xlsx"])
        rows = list(workbook.active.values)
        self.assertEqual(rows[0], ("plant_code", "area"))
        self.assertEqual(rows[1], ("P-001", 4.5))
        self.assertEqual(len(rows), 2)

    def test_integration_lists_files_with_validated_rows_by_department(self):
        green_session = ImportSession.objects.create(
            file_name="Green mixed.xlsx",
            department="REFORESTATION",
            status="IN_REVIEW",
            total_rows=3,
            created_by=self.user,
        )
        ImportRow.objects.create(
            session=green_session,
            row_number=2,
            normalized_data={"plant_code": "P-001"},
            status=ImportRow.RowStatus.VALIDATED,
        )
        ImportRow.objects.create(
            session=green_session,
            row_number=3,
            normalized_data={"plant_code": "P-002"},
            status=ImportRow.RowStatus.REJECTED,
        )
        ImportRow.objects.create(
            session=green_session,
            row_number=4,
            normalized_data={"plant_code": "P-003"},
            status=ImportRow.RowStatus.IN_REVIEW,
        )
        ImportSession.objects.create(
            file_name="Green without validated rows.xlsx",
            department="REFORESTATION",
            status="IN_REVIEW",
            total_rows=1,
            created_by=self.user,
        )
        blue_session = ImportSession.objects.create(
            file_name="Blue ready.xlsx",
            department="MANGROVE",
            status="VALIDATED",
            total_rows=1,
            created_by=self.user,
        )
        ImportRow.objects.create(
            session=blue_session,
            row_number=2,
            normalized_data={"plant_code": "B-001"},
            status=ImportRow.RowStatus.VALIDATED,
        )
        client = APIClient()
        client.force_authenticate(user=self.user)

        green_response = client.get("/api/erp/reforestation/eligible/")
        blue_response = client.get("/api/erp/mangrove/eligible/")

        self.assertEqual(green_response.status_code, 200)
        self.assertEqual(len(green_response.data["files"]), 1)
        self.assertEqual(green_response.data["files"][0]["session_id"], green_session.pk)
        self.assertEqual(green_response.data["files"][0]["validated_rows"], 1)
        self.assertEqual(green_response.data["files"][0]["rejected_rows"], 1)
        self.assertEqual(green_response.data["files"][0]["review_rows"], 1)
        self.assertEqual(blue_response.data["files"][0]["file_name"], "Blue ready.xlsx")

    def test_integration_can_remove_ready_file_without_deleting_data(self):
        session = ImportSession.objects.create(
            file_name="Green ready.xlsx",
            department="REFORESTATION",
            status="VALIDATED",
            total_rows=1,
            created_by=self.user,
        )
        row = ImportRow.objects.create(
            session=session,
            row_number=2,
            normalized_data={"plant_code": "P-001"},
            status=ImportRow.RowStatus.VALIDATED,
        )
        client = APIClient()
        client.force_authenticate(user=self.user)
        url = f"/api/erp/reforestation/eligible/{session.pk}/"

        response = client.delete(url)

        self.assertEqual(response.status_code, 200)
        session.refresh_from_db()
        self.assertTrue(session.excluded_from_erp)
        self.assertTrue(ImportRow.objects.filter(pk=row.pk).exists())
        listed_files = client.get("/api/erp/reforestation/eligible/")
        self.assertEqual(listed_files.data["files"], [])
        excluded_files = client.get("/api/erp/reforestation/eligible/?excluded=1")
        self.assertEqual(excluded_files.data["files"][0]["session_id"], session.pk)
        export = client.get(
            f"/api/erp/reforestation/validated-export/?session_id={session.pk}"
        )
        self.assertEqual(export.status_code, 404)

        restore = client.post(url)

        self.assertEqual(restore.status_code, 200)
        session.refresh_from_db()
        self.assertFalse(session.excluded_from_erp)
        self.assertEqual(
            client.get("/api/erp/reforestation/eligible/").data["files"][0]["session_id"],
            session.pk,
        )

    def test_integration_cannot_remove_file_from_another_department(self):
        session = ImportSession.objects.create(
            file_name="Blue ready.xlsx",
            department="MANGROVE",
            status="VALIDATED",
            total_rows=1,
            created_by=self.user,
        )
        client = APIClient()
        client.force_authenticate(user=self.user)

        response = client.delete(f"/api/erp/reforestation/eligible/{session.pk}/")

        self.assertEqual(response.status_code, 404)
        session.refresh_from_db()
        self.assertFalse(session.excluded_from_erp)

    def test_integration_cannot_restore_file_without_validated_rows(self):
        session = ImportSession.objects.create(
            file_name="No longer valid.xlsx",
            department="REFORESTATION",
            status="IN_REVIEW",
            excluded_from_erp=True,
            total_rows=1,
            created_by=self.user,
        )
        ImportRow.objects.create(
            session=session,
            row_number=2,
            normalized_data={"plant_code": "P-001"},
            status=ImportRow.RowStatus.REJECTED,
        )
        client = APIClient()
        client.force_authenticate(user=self.user)

        response = client.post(f"/api/erp/reforestation/eligible/{session.pk}/")

        self.assertEqual(response.status_code, 409)
        session.refresh_from_db()
        self.assertTrue(session.excluded_from_erp)

    def test_validated_export_can_be_limited_to_one_session(self):
        selected_session = ImportSession.objects.create(
            file_name="Selected.xlsx",
            department="REFORESTATION",
            status="VALIDATED",
            total_rows=1,
            created_by=self.user,
        )
        other_session = ImportSession.objects.create(
            file_name="Other.xlsx",
            department="REFORESTATION",
            status="VALIDATED",
            total_rows=1,
            created_by=self.user,
        )
        for session, value in ((selected_session, "selected"), (other_session, "other")):
            ImportRow.objects.create(
                session=session,
                row_number=2,
                normalized_data={"plant_code": value},
                status=ImportRow.RowStatus.VALIDATED,
            )
        client = APIClient()
        client.force_authenticate(user=self.user)

        response = client.get(
            f"/api/erp/reforestation/validated-export/?session_id={selected_session.pk}"
        )

        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(io.BytesIO(response.content), read_only=True, data_only=True)
        self.assertEqual(list(workbook.active.values), [("plant_code",), ("selected",)])

    def test_gemini_cleaning_rejects_added_columns_and_preserves_rows(self):
        original = {"plant_code": " P-001 ", "area": "4"}
        valid_result = {
            "rows": [{
                "row_index": 0,
                "confidence": 0.98,
                "values": {"plant_code": "P-001", "area": "4"},
                "changes": ["plant_code"],
                "issues": [],
            }],
        }
        with patch("imports_app.ai_service._generate_json", return_value=valid_result):
            suggestions = clean_spreadsheet_rows("x.xlsx", list(original), [original], {"code": "T"})
        self.assertEqual(suggestions[0]["values"]["plant_code"], "P-001")
        self.assertEqual(original["plant_code"], " P-001 ")

        invalid_result = {
            "rows": [{
                "row_index": 0,
                "confidence": 0.98,
                "values": {"plant_code": "P-001", "area": "4", "invented": "value"},
                "changes": ["plant_code"],
                "issues": [],
            }],
        }
        with patch("imports_app.ai_service._generate_json", return_value=invalid_result):
            with self.assertRaises(AIServiceError):
                clean_spreadsheet_rows("x.xlsx", list(original), [original], {"code": "T"})

    def test_ai_cleaning_preserves_original_import_row_values(self):
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = "Plantations"
        worksheet.append(["plant_code", "area"])
        worksheet.append([" P-005 ", "4"])
        content = io.BytesIO()
        workbook.save(content)
        workbook.close()
        metadata = {
            "name": "plantations.xlsx",
            "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "owners": [{"emailAddress": "operator@bondy.earth"}],
        }
        with (
            patch("imports_app.ingestion.get_drive_file", return_value=metadata),
            patch("imports_app.ingestion.download_drive_file", return_value=content.getvalue()),
            patch(
                "imports_app.ingestion.clean_spreadsheet_rows",
                return_value=[{
                    "values": {"plant_code": "P-005", "area": "4"},
                    "confidence": 0.98,
                    "changes": ["plant_code"],
                    "issues": [],
                }],
            ) as clean_rows,
        ):
            result = import_discovered_file(
                self.user,
                self.account,
                "drive-ai-clean",
                GoogleSourceType.DRIVE_FILE,
                self.data_type,
                use_ai=True,
            )

        self.assertEqual(result["ai_rows_changed"], 1)
        imported = ImportedRow.objects.get()
        self.assertEqual(imported.original_values["plant_code"], " P-005 ")
        self.assertEqual(ImportSession.objects.get().rows.get().raw_data["plant_code"], "P-005")
        ai_processing = Processing.objects.get(mode="IA")
        self.assertEqual(ai_processing.confidence_score, Decimal("0.9800"))
        self.assertEqual(ai_processing.proposed_mapping["changes"], ["plant_code"])
        clean_rows.assert_called_once()

    def test_auto_collection_skips_files_below_classification_threshold(self):
        discovered = {
            "files": [{
                "id": "unclassified-file",
                "name": "unknown.xlsx",
                "kind": GoogleSourceType.DRIVE_FILE,
                "location": "Google Drive",
                "modified_at": None,
                "tab_name": "",
            }],
            "warnings": [],
        }
        with (
            patch("imports_app.ingestion.require_gemini_configuration"),
            patch("imports_app.ingestion.discover_google_files", return_value=discovered),
            patch(
                "imports_app.ingestion.preview_discovered_file",
                return_value={"file_name": "unknown.xlsx", "headers": ["x"], "rows": []},
            ),
            patch(
                "imports_app.ingestion.classify_spreadsheet",
                return_value={"data_type_code": None, "confidence": 0.42, "reason": "Inconnu"},
            ),
            patch("imports_app.ingestion.import_discovered_file") as import_file,
        ):
            result = auto_collect_and_process(self.user)

        self.assertEqual(result["outcome"], "needs_review")
        self.assertEqual(result["sessions_created"], 0)
        self.assertEqual(result["unclassified"], 1)
        import_file.assert_not_called()

    def test_auto_collection_limits_analysis_to_selected_drive_files(self):
        discovered = {
            "files": [
                {
                    "id": "selected-file",
                    "name": "selected.xlsx",
                    "kind": GoogleSourceType.DRIVE_FILE,
                    "location": "Google Drive",
                    "modified_at": None,
                    "tab_name": "",
                },
                {
                    "id": "other-file",
                    "name": "other.xlsx",
                    "kind": GoogleSourceType.DRIVE_FILE,
                    "location": "Google Drive",
                    "modified_at": None,
                    "tab_name": "",
                },
            ],
            "warnings": [],
        }
        selected_files = [{
            "id": "selected-file",
            "kind": GoogleSourceType.DRIVE_FILE,
        }]
        with (
            patch("imports_app.ingestion.require_gemini_configuration"),
            patch("imports_app.ingestion.discover_google_files", return_value=discovered),
            patch(
                "imports_app.ingestion.preview_discovered_file",
                return_value={"file_name": "selected.xlsx", "headers": ["x"], "rows": []},
            ) as preview,
            patch(
                "imports_app.ingestion.classify_spreadsheet",
                return_value={"data_type_code": None, "confidence": 0.4, "reason": "Inconnu"},
            ),
        ):
            result = auto_collect_and_process(self.user, selected_files=selected_files)

        self.assertEqual(result["files_scanned"], 1)
        preview.assert_called_once_with(
            self.account,
            "selected-file",
            GoogleSourceType.DRIVE_FILE,
        )

    def test_auto_collection_processes_unconfigured_files_as_generic_green(self):
        self.data_type.active = False
        self.data_type.save(update_fields=["active"])
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = "Data"
        worksheet.append(["code", "surface"])
        worksheet.append(["G-001", 12])
        content = io.BytesIO()
        workbook.save(content)
        workbook.close()
        discovered = {
            "files": [{
                "id": "generic-green-file",
                "name": "green-data.xlsx",
                "kind": GoogleSourceType.DRIVE_FILE,
                "location": "Google Drive",
                "modified_at": None,
                "tab_name": "",
            }],
            "warnings": [],
        }
        metadata = {
            "name": "green-data.xlsx",
            "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "owners": [{"emailAddress": "operator@bondy.earth"}],
        }
        with (
            patch.dict("os.environ", {"GEMINI_API_KEY": ""}),
            patch("imports_app.ingestion.discover_google_files", return_value=discovered),
            patch("imports_app.ingestion.get_drive_file", return_value=metadata),
            patch("imports_app.ingestion.download_drive_file", return_value=content.getvalue()),
        ):
            result = auto_collect_and_process(self.user)

        session = ImportSession.objects.get()
        row = session.rows.get()
        normalized = NormalizedData.objects.get()
        self.assertEqual(result["outcome"], "imported")
        self.assertEqual(result["sessions_created"], 1)
        self.assertEqual(result["rows_processed"], 1)
        self.assertEqual(session.data_type.code, "AUTO_IMPORT_GREEN")
        self.assertEqual(session.department, "REFORESTATION")
        self.assertEqual(row.status, ImportRow.RowStatus.IN_REVIEW)
        self.assertIn("Aucun mapping ni contrôle métier", row.validation_message)
        self.assertIn("code", row.validation_message)
        self.assertEqual(row.normalized_data, {"code": "G-001", "surface": 12})
        self.assertEqual(normalized.normalized_data, row.raw_data)
        self.assertEqual(normalized.status, NormalizedDataStatus.NORMALIZED)

    def test_auto_collection_allows_selected_generic_blue_type(self):
        self.data_type.active = False
        self.data_type.save(update_fields=["active"])
        blue_type = ensure_generic_import_types()["BLUE"]
        discovered = {
            "files": [{
                "id": "blue-file",
                "name": "blue.xlsx",
                "kind": GoogleSourceType.DRIVE_FILE,
                "location": "Google Drive",
                "modified_at": None,
                "tab_name": "",
            }],
            "warnings": [],
        }
        with (
            patch.dict("os.environ", {"GEMINI_API_KEY": ""}),
            patch("imports_app.ingestion.discover_google_files", return_value=discovered),
            patch(
                "imports_app.ingestion.import_discovered_file",
                return_value={"sessions_created": 0, "session_id": None},
            ) as import_file,
        ):
            auto_collect_and_process(
                self.user,
                selected_file_types=[{
                    "id": "blue-file",
                    "kind": GoogleSourceType.DRIVE_FILE,
                    "data_type_id": str(blue_type.pk),
                }],
                expected_department="BLUE",
            )

        self.assertEqual(import_file.call_args.args[4], blue_type)
        self.assertFalse(import_file.call_args.kwargs["use_ai"])

    def test_auto_collection_limits_classification_to_selected_department(self):
        blue_type = DataType.objects.create(
            code="BLUE_CLASSIFICATION_TEST",
            name="Plantations Blue",
            department="BLUE",
            erp_target_table="PlantationsBlue",
            erp_endpoint="/plantations-blue",
            integration_order=1,
            active=True,
        )
        discovered = {
            "files": [{
                "id": "blue-classification-file",
                "name": "plantations.xlsx",
                "kind": GoogleSourceType.DRIVE_FILE,
                "location": "Google Drive",
                "modified_at": None,
                "tab_name": "",
            }],
            "warnings": [],
        }
        with (
            patch("imports_app.ingestion.require_gemini_configuration"),
            patch("imports_app.ingestion.discover_google_files", return_value=discovered),
            patch(
                "imports_app.ingestion.preview_discovered_file",
                return_value={"file_name": "plantations.xlsx", "headers": [], "rows": []},
            ),
            patch(
                "imports_app.ingestion.classify_spreadsheet",
                return_value={
                    "data_type_code": blue_type.code,
                    "confidence": 0.96,
                    "reason": "Correspondance du schéma.",
                },
            ) as classify,
            patch(
                "imports_app.ingestion.import_discovered_file",
                return_value={"sessions_created": 0, "session_id": None},
            ) as import_file,
        ):
            result = auto_collect_and_process(self.user, expected_department="BLUE")

        schema = classify.call_args.args[3]
        self.assertEqual([item["department"] for item in schema], ["BLUE"])
        self.assertEqual(import_file.call_args.args[4], blue_type)
        self.assertEqual(result["sessions_created"], 0)

    def test_auto_collection_classifies_imports_and_runs_deterministic_controls(self):
        session = ImportSession.objects.create(
            file_name="plantations.xlsx",
            google_source=self.source,
            data_type=self.data_type,
            department="REFORESTATION",
            status="IN_REVIEW",
            total_rows=1,
            created_by=self.user,
        )
        discovered = {
            "files": [{
                "id": "new-plantations",
                "name": "plantations.xlsx",
                "kind": GoogleSourceType.DRIVE_FILE,
                "location": "Google Drive",
                "modified_at": None,
                "tab_name": "",
            }],
            "warnings": [],
        }
        with (
            patch("imports_app.ingestion.require_gemini_configuration"),
            patch("imports_app.ingestion.discover_google_files", return_value=discovered),
            patch(
                "imports_app.ingestion.preview_discovered_file",
                return_value={"file_name": "plantations.xlsx", "headers": ["plant_code"], "rows": []},
            ),
            patch(
                "imports_app.ingestion.classify_spreadsheet",
                return_value={
                    "data_type_code": self.data_type.code,
                    "confidence": 0.96,
                    "reason": "Correspondance du schéma.",
                },
            ),
            patch(
                "imports_app.ingestion.import_discovered_file",
                return_value={
                    "sessions_created": 1,
                    "session_id": session.pk,
                    "ai_rows_changed": 2,
                    "ai_rows_flagged": 1,
                },
            ) as import_file,
            patch(
                "imports_app.ingestion.process_session",
                return_value={"rows_processed": 3, "rows_in_error": 1, "rows_for_review": 2},
            ) as process,
        ):
            result = auto_collect_and_process(self.user)

        self.assertEqual(result["outcome"], "imported")
        self.assertEqual(result["sessions_created"], 1)
        self.assertEqual(result["rows_processed"], 3)
        self.assertEqual(result["rows_cleaned"], 2)
        self.assertEqual(result["rows_flagged"], 1)
        self.assertEqual(result["rows_in_error"], 1)
        self.assertEqual(result["rows_for_review"], 2)
        self.assertTrue(import_file.call_args.kwargs["use_ai"])
        process.assert_called_once()

    def test_discovery_endpoint_lists_files_for_the_connected_account(self):
        client = APIClient()
        client.force_login(self.user)
        discovered = {"files": [{
            "id": "drive-excel",
            "name": "plantations.xlsx",
            "kind": GoogleSourceType.DRIVE_FILE,
            "location": "Google Drive",
            "modified_at": None,
            "tab_name": "",
        }], "warnings": []}
        with (
            patch("imports_app.views.get_google_account_for_user", return_value=self.account),
            patch("imports_app.views.discover_google_files", return_value=discovered),
        ):
            response = client.get("/api/google/discoveries/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["files"][0]["id"], "drive-excel")
        self.assertFalse(response.data["files"][0]["imported"])

    def test_google_sources_provides_green_default_and_blue_generic_types(self):
        self.data_type.active = False
        self.data_type.save(update_fields=["active"])
        client = APIClient()
        client.force_login(self.user)
        with (
            patch("imports_app.views.get_google_account_for_user", return_value=self.account),
            patch("imports_app.views.get_erp_schema", side_effect=ERPConfigurationError("offline")),
        ):
            response = client.get("/api/google/sources/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["code"] for item in response.data["data_types"]],
            ["AUTO_IMPORT_GREEN", "AUTO_IMPORT_BLUE"],
        )
        self.assertTrue(all(item["is_generic"] for item in response.data["data_types"]))

    def test_google_sources_provides_generic_type_for_unconfigured_department(self):
        client = APIClient()
        client.force_login(self.user)
        with (
            patch("imports_app.views.get_google_account_for_user", return_value=self.account),
            patch("imports_app.views.get_erp_schema", side_effect=ERPConfigurationError("offline")),
        ):
            response = client.get("/api/google/sources/")

        self.assertEqual(response.status_code, 200)
        types_by_department = {
            item["department"]: item for item in response.data["data_types"]
        }
        self.assertEqual(types_by_department["GREEN"]["code"], self.data_type.code)
        self.assertFalse(types_by_department["GREEN"]["is_generic"])
        self.assertEqual(types_by_department["BLUE"]["code"], "AUTO_IMPORT_BLUE")
        self.assertTrue(types_by_department["BLUE"]["is_generic"])

    def test_google_sources_filters_configuration_for_selected_department(self):
        client = APIClient()
        client.force_login(self.user)
        with (
            patch("imports_app.views.get_google_account_for_user", return_value=self.account),
            patch("imports_app.views.get_erp_schema", side_effect=ERPConfigurationError("offline")),
        ):
            response = client.get("/api/google/sources/?department=BLUE")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["department"] for item in response.data["data_types"]],
            ["BLUE"],
        )
        self.assertEqual(response.data["data_types"][0]["code"], "AUTO_IMPORT_BLUE")
        self.assertEqual(response.data["sources"], [])

    def test_google_sources_syncs_green_destinations_from_live_erp_schema(self):
        DataType.objects.create(
            code="agro_plantations",
            name="Plantations stale",
            department="GREEN",
            erp_target_table="stale_table_name",
            erp_endpoint="agro_plantations",
            integration_order=2,
            active=True,
        )
        client = APIClient()
        client.force_login(self.user)
        schema = {
            "connected": True,
            "supported_forms": ["agro_plantations", "agro_peasants"],
            "supported_destinations": [
                {
                    "code": "agro_plantations",
                    "department": "GREEN",
                    "section": "Gestion des plantations",
                    "name": "Plantations ERP",
                    "target_table": "agro_plantations",
                    "actual_table_found": True,
                },
                {
                    "code": "agro_peasants",
                    "department": "GREEN",
                    "section": "Pré-registre",
                    "name": "Paysans ERP",
                    "target_table": "stale_peasants_table",
                    "actual_table_found": False,
                },
            ],
            "models": [{
                "table": "agro_plantations",
                "name": "Plantations",
                "fields": [{
                    "name": "plant_code",
                    "column": "plant_code",
                    "type": "String",
                    "kind": "scalar",
                    "required": False,
                    "list": False,
                    "id": False,
                    "has_default": False,
                    "relation": None,
                }],
            }],
            "database": {
                "tables": [{"name": "agro_plantations", "columns": [{"name": "plant_code"}]}],
                "relations": [],
            },
        }
        with (
            patch("imports_app.views.get_google_account_for_user", return_value=self.account),
            patch("imports_app.views.get_erp_schema", return_value=schema),
        ):
            response = client.get("/api/google/sources/?department=GREEN")

        self.assertEqual(response.status_code, 200)
        green_types = response.data["data_types"]
        self.assertEqual([item["code"] for item in green_types], ["agro_plantations"])
        self.assertEqual(green_types[0]["target_table"], "agro_plantations")
        self.assertEqual(green_types[0]["section"], "Gestion des plantations")
        self.assertEqual(response.data["erp_forms"][0]["actual_table_found"], True)

    def test_dashboard_returns_only_the_selected_workspace_data(self):
        from imports_app.models import ImportRow

        blue_session = ImportSession.objects.create(
            file_name="mangrove.xlsx",
            google_source=self.source,
            data_type=self.data_type,
            department="MANGROVE",
            status="IN_REVIEW",
        )
        green_session = ImportSession.objects.create(
            file_name="reboisement.xlsx",
            google_source=self.source,
            data_type=self.data_type,
            department="REFORESTATION",
            status="PENDING",
        )
        ImportRow.objects.create(
            session=blue_session,
            row_number=2,
            status=ImportRow.RowStatus.VALIDATED,
        )
        ImportRow.objects.create(
            session=blue_session,
            row_number=3,
            status=ImportRow.RowStatus.REJECTED,
        )
        ImportRow.objects.create(
            session=green_session,
            row_number=2,
            status=ImportRow.RowStatus.VALIDATED,
        )
        client = APIClient()
        client.force_login(self.user)

        response = client.get("/api/dashboard/?department=BLUE")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["department"], "BLUE")
        self.assertEqual(response.data["sessions_in_progress"], 1)
        self.assertEqual(response.data["validated_rows"], 1)
        self.assertEqual(response.data["error_rows"], 1)
        self.assertEqual(
            [item["id"] for item in response.data["recent_sessions"]],
            [blue_session.pk],
        )
        self.assertNotIn("departments", response.data)

    def test_sessions_endpoint_filters_workspace_data(self):
        blue_session = ImportSession.objects.create(
            file_name="mangrove.xlsx",
            google_source=self.source,
            data_type=self.data_type,
            department="MANGROVE",
        )
        ImportSession.objects.create(
            file_name="reboisement.xlsx",
            google_source=self.source,
            data_type=self.data_type,
            department="REFORESTATION",
        )
        client = APIClient()
        client.force_login(self.user)
        session = client.session
        session["bondy_portal_role"] = "ADMIN"
        session.save()

        response = client.get("/api/sessions/?department=BLUE")

        self.assertEqual(response.status_code, 200)
        returned_ids = [
            item["id"] for item in (
                response.data["results"] if isinstance(response.data, dict) else response.data
            )
        ]
        self.assertEqual(returned_ids, [blue_session.pk])

    def test_drive_folder_endpoint_returns_catalog_for_connected_account(self):
        client = APIClient()
        client.force_login(self.user)
        catalog = {
            "folders": [{"id": "folder-1", "name": "Données", "parent_id": None}],
            "files": [{
                "id": "sheet-1",
                "name": "Plantations",
                "kind": GoogleSourceType.GOOGLE_SHEET,
                "parent_id": "folder-1",
            }],
            "warnings": [],
        }
        with (
            patch("imports_app.views.get_google_account_for_user", return_value=self.account),
            patch("imports_app.views.discover_drive_folders", return_value=catalog) as discover,
        ):
            response = client.get("/api/google/drive/folders/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, catalog)
        discover.assert_called_once_with(self.account)

    def test_discovery_import_endpoint_uses_selected_data_type(self):
        client = APIClient()
        client.force_login(self.user)
        with (
            patch("imports_app.views.get_google_account_for_user", return_value=self.account),
            patch(
                "imports_app.views.import_discovered_file",
                return_value={"outcome": "imported", "sessions_created": 1, "detail": "Importé."},
            ) as import_file,
        ):
            response = client.post(
                "/api/google/discoveries/",
                {
                    "file_id": "drive-excel",
                    "kind": GoogleSourceType.DRIVE_FILE,
                    "data_type_id": str(self.data_type.pk),
                },
                format="json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["outcome"], "imported")
        self.assertEqual(import_file.call_args.args[3], GoogleSourceType.DRIVE_FILE)
        self.assertEqual(import_file.call_args.args[4], self.data_type)

    def test_collection_reports_when_no_active_source_is_configured(self):
        self.source.active = False
        self.source.save(update_fields=["active"])

        result = collect_configured_sources(self.user)

        self.assertEqual(result["outcome"], "not_configured")
        self.assertEqual(result["sources_checked"], 0)
        self.assertEqual(result["sessions_created"], 0)
        self.assertIn("Traitement > Sources Google", result["detail"])

    def test_collection_reports_source_without_active_tabs(self):
        self.tab.active = False
        self.tab.save(update_fields=["active"])

        result = collect_configured_sources(self.user)

        self.assertEqual(result["outcome"], "not_configured")
        self.assertEqual(result["sources_checked"], 0)
        self.assertIn("onglet actif", result["detail"])

    def test_collection_reports_when_source_has_no_new_files(self):
        with patch("imports_app.ingestion.list_drive_files", return_value={"files": []}):
            result = collect_configured_sources(self.user)

        self.assertEqual(result["outcome"], "no_new_data")
        self.assertEqual(result["sources_checked"], 1)
        self.assertEqual(result["sessions_created"], 0)
        self.assertIn("aucune nouvelle session", result["detail"])

    def test_processing_applies_mapping_rules_and_persists_controls(self):
        session = ImportSession.objects.create(
            file_name="plantations.xlsx",
            google_source=self.source,
            data_type=self.data_type,
            department="REFORESTATION",
            status="IN_REVIEW",
            total_rows=4,
            created_by=self.user,
            source_reference="test-processing-session",
        )
        from imports_app.domain_models import ImportJob, ImportStatus, ImportedRowStatus, SyncStatus, SyncTrigger, Synchronization, Validation, ValidationStatus
        from django.utils import timezone

        synchronization = Synchronization.objects.create(
            google_source=self.source,
            trigger=SyncTrigger.SCHEDULED,
            started_at=timezone.now(),
            finished_at=timezone.now(),
            status=SyncStatus.IMPORT_CREATED,
        )
        job = ImportJob.objects.create(
            synchronization=synchronization,
            google_source=self.source,
            code="IMP-TEST-PROCESS",
            started_at=timezone.now(),
            status=ImportStatus.TO_VALIDATE,
            total_rows=4,
            new_rows=4,
            modified_rows=0,
            error_rows=0,
        )
        session.import_job = job
        session.save(update_fields=["import_job"])
        Validation.objects.create(
            import_job=job,
            validated_by=self.portal_user,
            status=ValidationStatus.PENDING,
        )
        imported_rows = [
            ImportedRow.objects.create(
                import_job=job,
                source_tab=self.tab,
                row_number=index,
                original_values=data,
                row_fingerprint=f"fingerprint-{index}",
                status=ImportedRowStatus.NEW,
            )
            for index, data in enumerate(
                [
                    {"plant_code": "P-001"},
                    {"plant_code": ""},
                    {"plant_code": "P-001"},
                    {"plant_code": "P-002", "surface": "incorrect", "notes": "à vérifier"},
                ],
                start=2,
            )
        ]
        from imports_app.models import ImportRow as PortalImportRow

        PortalImportRow.objects.create(
            session=session,
            row_number=2,
            raw_data={"plant_code": "P-001"},
            imported_row=imported_rows[0],
        )
        PortalImportRow.objects.create(
            session=session,
            row_number=3,
            raw_data={"plant_code": ""},
            imported_row=imported_rows[1],
        )
        PortalImportRow.objects.create(
            session=session,
            row_number=4,
            raw_data={"plant_code": "P-001"},
            imported_row=imported_rows[2],
        )
        PortalImportRow.objects.create(
            session=session,
            row_number=5,
            raw_data={"plant_code": "P-002", "surface": "incorrect", "notes": "à vérifier"},
            imported_row=imported_rows[3],
        )
        FieldMapping.objects.create(
            data_type=self.data_type,
            source_column="plant_code",
            target_field="code",
            value_type=ValueType.TEXT,
            required=True,
            version=1,
            active=True,
        )
        ValidationRule.objects.create(
            data_type=self.data_type,
            field_name="code",
            rule_type=RuleType.REQUIRED,
            parameters={},
            severity=RuleSeverity.BLOCKING,
            version=1,
            active=True,
        )
        ValidationRule.objects.create(
            data_type=self.data_type,
            field_name="surface",
            rule_type=RuleType.FORMAT,
            parameters={"pattern": r"^\d+$"},
            severity=RuleSeverity.WARNING,
            version=1,
            active=True,
        )

        result = process_session(session)

        self.assertEqual(result["rows_processed"], 4)
        self.assertEqual(result["rows_valid"], 0)
        self.assertEqual(result["rows_in_error"], 1)
        self.assertEqual(result["rows_for_review"], 3)
        self.assertEqual(result["rows_flagged"], 4)
        self.assertEqual(NormalizedData.objects.count(), 4)
        self.assertEqual(Processing.objects.count(), 4)
        self.assertEqual(Control.objects.count(), 2)
        self.assertEqual(session.rows.get(row_number=2).normalized_data, {"code": "P-001"})
        self.assertEqual(session.rows.get(row_number=3).status, "REJECTED")
        for row_number in (2, 4):
            row = session.rows.get(row_number=row_number)
            self.assertEqual(row.status, ImportRow.RowStatus.IN_REVIEW)
            self.assertIn("Doublon potentiel", row.validation_message)
        warning_row = session.rows.get(row_number=5)
        self.assertEqual(warning_row.status, ImportRow.RowStatus.IN_REVIEW)
        self.assertIn("format du champ est invalide", warning_row.validation_message)
        self.assertIn("notes", warning_row.validation_message)
        self.assertEqual(session.status, "IN_REVIEW")

    def test_processing_history_and_run_are_scoped_to_workspace_department(self):
        blue_session = ImportSession.objects.create(
            file_name="mangrove.xlsx",
            google_source=self.source,
            data_type=self.data_type,
            department="MANGROVE",
        )
        green_session = ImportSession.objects.create(
            file_name="reboisement.xlsx",
            google_source=self.source,
            data_type=self.data_type,
            department="REFORESTATION",
        )
        client = APIClient()
        client.force_login(self.user)
        session = client.session
        session["bondy_portal_role"] = "ADMIN"
        session.save()

        history = client.get("/api/processing/history/?department=BLUE")
        wrong_department_run = client.post(
            "/api/processing/run/",
            {"session_id": green_session.pk, "department": "BLUE"},
            format="json",
        )

        self.assertEqual(history.status_code, 200)
        self.assertEqual(
            [item["id"] for item in history.data["history"]],
            [blue_session.pk],
        )
        self.assertEqual(wrong_department_run.status_code, 409)

    def test_reprocessing_google_sheet_rereads_source_before_validating(self):
        source = GoogleSource.objects.create(
            google_account=self.account,
            source_type=GoogleSourceType.GOOGLE_SHEET,
            google_file_id="audit-reprocess-sheet",
            source_name="Audit source",
            department="GREEN",
            trigger_mode=SourceTriggerMode.SCHEDULED,
            frequency_minutes=60,
            active=True,
        )
        session = ImportSession.objects.create(
            file_name="Audit source — Audit complet",
            google_source=source,
            data_type=self.data_type,
            department="REFORESTATION",
        )
        client = APIClient()
        client.force_login(self.user)
        user_session = client.session
        user_session["bondy_portal_role"] = "ADMIN"
        user_session.save()
        with (
            patch("imports_app.views.get_google_account_for_user", return_value=self.account),
            patch(
                "imports_app.views.import_discovered_file",
                return_value={"session_ids": [session.pk]},
            ) as import_source,
            patch(
                "imports_app.views.process_session",
                return_value={
                    "session_id": session.pk,
                    "rows_processed": 14,
                    "rows_valid": 14,
                    "rows_in_error": 0,
                    "rows_for_review": 0,
                    "rows_flagged": 0,
                    "mappings_applied": 2,
                    "rules_applied": 1,
                    "mode": "REGLES",
                },
            ),
        ):
            response = client.post(
                "/api/processing/run/",
                {"session_id": session.pk, "department": "GREEN"},
                format="json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["source_refreshed"])
        self.assertEqual(response.data["rows_processed"], 14)
        import_source.assert_called_once()
        self.assertEqual(import_source.call_args.args[2], source.google_file_id)
        self.assertEqual(import_source.call_args.args[3], GoogleSourceType.GOOGLE_SHEET)

    def test_reprocessing_revalidates_latest_session_for_every_sheet_tab(self):
        from imports_app.domain_models import (
            ImportJob,
            ImportStatus,
            ImportedRowStatus,
            SyncStatus,
            SyncTrigger,
            Synchronization,
        )

        source = GoogleSource.objects.create(
            google_account=self.account,
            source_type=GoogleSourceType.GOOGLE_SHEET,
            google_file_id="audit-multi-tab-reprocess",
            source_name="Audit multi-feuilles",
            department="GREEN",
            trigger_mode=SourceTriggerMode.SCHEDULED,
            frequency_minutes=60,
            active=True,
        )
        sessions = []
        for index, tab_name in enumerate(("Audit complet", "Suivi plants"), start=1):
            tab = SourceTab.objects.create(
                google_source=source,
                data_type=self.data_type,
                tab_name=tab_name,
                header_row=1,
                active=True,
            )
            now = timezone.now()
            synchronization = Synchronization.objects.create(
                google_source=source,
                trigger=SyncTrigger.SCHEDULED,
                started_at=now,
                finished_at=now,
                status=SyncStatus.IMPORT_CREATED,
            )
            job = ImportJob.objects.create(
                synchronization=synchronization,
                google_source=source,
                code=f"REPROCESS-{index}",
                started_at=now,
                finished_at=now,
                status=ImportStatus.TO_VALIDATE,
                total_rows=1,
                new_rows=1,
                modified_rows=0,
                error_rows=0,
            )
            imported = ImportedRow.objects.create(
                import_job=job,
                source_tab=tab,
                row_number=2,
                original_values={"code": f"P-{index}"},
                row_fingerprint=f"reprocess-{index}",
                status=ImportedRowStatus.NEW,
            )
            sessions.append(ImportSession.objects.create(
                file_name=f"Audit multi-feuilles — {tab_name}",
                google_source=source,
                data_type=self.data_type,
                import_job=job,
                department="REFORESTATION",
                total_rows=1,
            ))
            ImportRow.objects.create(
                session=sessions[-1],
                imported_row=imported,
                row_number=2,
                raw_data=imported.original_values,
            )

        client = APIClient()
        client.force_login(self.user)
        user_session = client.session
        user_session["bondy_portal_role"] = "ADMIN"
        user_session.save()
        processed = {
            "rows_processed": 1,
            "rows_valid": 1,
            "rows_in_error": 0,
            "rows_for_review": 0,
            "rows_flagged": 0,
            "mappings_applied": 1,
            "rules_applied": 1,
        }
        with (
            patch("imports_app.views.get_google_account_for_user", return_value=self.account),
            patch(
                "imports_app.views.import_discovered_file",
                return_value={"session_ids": [], "sheets_scanned": 2, "rows_scanned": 2},
            ),
            patch("imports_app.views.process_session", return_value=processed) as process,
        ):
            response = client.post(
                "/api/processing/run/",
                {"session_id": sessions[0].pk, "department": "GREEN"},
                format="json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(process.call_count, 2)
        self.assertEqual(response.data["sheets_scanned"], 2)
        self.assertEqual(response.data["rows_scanned"], 2)
        self.assertEqual(set(response.data["session_ids"]), {item.pk for item in sessions})

    def test_anomaly_rows_return_fields_to_highlight_in_the_sheet_preview(self):
        session = ImportSession.objects.create(
            file_name="Audit — Audit complet",
            google_source=self.source,
            data_type=self.data_type,
            department="REFORESTATION",
            total_rows=1,
        )
        row = ImportRow.objects.create(
            session=session,
            row_number=4,
            raw_data={"plant_code": "", "area": "wrong"},
            status=ImportRow.RowStatus.REJECTED,
            validation_message="plant_code est obligatoire.",
        )
        client = APIClient()
        client.force_login(self.user)
        user_session = client.session
        user_session["bondy_portal_role"] = "ADMIN"
        user_session.save()

        response = client.get(f"/api/sessions/{session.pk}/rows/?anomalies=1")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data[0]["id"], row.pk)
        self.assertEqual(response.data[0]["anomaly_columns"], ["plant_code"])

    @patch("imports_app.views.get_drive_file")
    def test_source_can_only_be_linked_to_the_current_bondy_account(self, get_drive_file):
        client = APIClient()
        client.force_login(self.user)
        session = client.session
        session["bondy_portal_role"] = "ADMIN"
        session.save()
        get_drive_file.return_value = {
            "id": "new-bondy-folder",
            "name": "Reboisement",
            "mimeType": "application/vnd.google-apps.folder",
            "owners": [{"emailAddress": self.user.email}],
        }

        response = client.post(
            "/api/google/sources/",
            {
                "source_type": GoogleSourceType.DRIVE_FOLDER,
                "google_file_id": "new-bondy-folder",
                "source_name": "Reboisement",
                "data_type_id": str(self.data_type.pk),
                "department": "GREEN",
                "tab_name": "Data",
                "header_row": 1,
                "frequency_minutes": 60,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        source = GoogleSource.objects.get(google_file_id="new-bondy-folder")
        self.assertEqual(source.google_account, self.account)
        self.assertTrue(source.tabs.filter(data_type=self.data_type, tab_name="Data").exists())

    @patch("imports_app.views.get_drive_file")
    def test_external_drive_ownership_is_rejected(self, get_drive_file):
        client = APIClient()
        client.force_login(self.user)
        session = client.session
        session["bondy_portal_role"] = "ADMIN"
        session.save()
        get_drive_file.return_value = {
            "id": "external-folder",
            "name": "Partagé depuis l'extérieur",
            "mimeType": "application/vnd.google-apps.folder",
            "owners": [{"emailAddress": "outside@example.com"}],
        }

        response = client.post(
            "/api/google/sources/",
            {
                "source_type": GoogleSourceType.DRIVE_FOLDER,
                "google_file_id": "external-folder",
                "source_name": "Partagé depuis l'extérieur",
                "data_type_id": str(self.data_type.pk),
                "department": "GREEN",
                "tab_name": "Data",
                "header_row": 1,
                "frequency_minutes": 60,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(GoogleSource.objects.filter(google_file_id="external-folder").exists())

    def test_local_files_are_not_accepted(self):
        client = APIClient()
        client.force_login(self.user)
        session = client.session
        session["bondy_portal_role"] = "ADMIN"
        session.save()

        response = client.post(
            "/api/sessions/upload/",
            {"file": SimpleUploadedFile("outside.csv", b"code\nX")},
            format="multipart",
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(ImportSession.objects.exists())

    @patch("imports_app.views.collect_configured_sources")
    def test_only_operator_validator_or_admin_can_sync_sources(self, collect_sources):
        client = APIClient()
        client.force_login(self.user)
        collect_sources.return_value = {
            "sources_checked": 0,
            "sessions_created": 0,
            "errors": 0,
            "detail": "Aucune source Google active n'est configurée.",
        }
        self.portal_user.role = "LECTEUR"
        self.portal_user.save(update_fields=["role"])

        forbidden = client.post("/api/sessions/sync/", {}, format="json")

        self.assertEqual(forbidden.status_code, 403)
        self.assertIn("lecture seule", forbidden.data["detail"])
        collect_sources.assert_not_called()

        self.portal_user.role = "OPERATEUR"
        self.portal_user.save(update_fields=["role"])
        allowed = client.post("/api/sessions/sync/", {}, format="json")

        self.assertEqual(allowed.status_code, 409)
        self.assertIn("Aucune source", allowed.data["detail"])
        collect_sources.assert_called_once()

    def test_sync_endpoint_returns_conflict_when_no_sources_are_configured(self):
        client = APIClient()
        client.force_login(self.user)
        session = client.session
        session["bondy_portal_role"] = "ADMIN"
        session.save()
        self.source.active = False
        self.source.save(update_fields=["active"])

        response = client.post("/api/sessions/sync/", {}, format="json")

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["outcome"], "not_configured")
        self.assertIn("Sources Google", response.data["detail"])

    def test_gmail_collection_ignores_external_senders(self):
        from imports_app.domain_models import GoogleSource

        gmail_source = GoogleSource.objects.create(
            google_account=self.account,
            source_type=GoogleSourceType.GMAIL_QUERY,
            google_file_id="subject:Plantation",
            source_name="Rapports plantations",
            department="GREEN",
            trigger_mode=SourceTriggerMode.SCHEDULED,
            frequency_minutes=60,
            active=True,
        )
        SourceTab.objects.create(
            google_source=gmail_source,
            data_type=self.data_type,
            tab_name="Data",
            header_row=1,
            active=True,
        )
        with (
            patch(
                "imports_app.ingestion.list_gmail_messages",
                return_value={"messages": [{"id": "external-message"}]},
            ) as list_messages,
            patch(
                "imports_app.ingestion.get_gmail_message",
                return_value={
                    "payload": {
                        "headers": [{"name": "From", "value": "outside@example.com"}],
                        "parts": [],
                    }
                },
            ),
            patch("imports_app.ingestion.get_gmail_attachment") as get_attachment,
        ):
            result = collect_configured_sources(self.user, GoogleSourceType.GMAIL_QUERY)

        self.assertIn("from:(bondy.earth)", list_messages.call_args.kwargs["query"])
        self.assertEqual(result["sessions_created"], 0)
        self.assertEqual(result["errors"], 0)
        get_attachment.assert_not_called()
        self.assertFalse(ImportSession.objects.exists())

    def test_sheets_collection_uses_the_linked_sheet_and_tab_mapping(self):
        sheet_source = GoogleSource.objects.create(
            google_account=self.account,
            source_type=GoogleSourceType.GOOGLE_SHEET,
            google_file_id="bondy-sheet-id",
            source_name="Suivi plantations",
            department="GREEN",
            trigger_mode=SourceTriggerMode.SCHEDULED,
            frequency_minutes=30,
            active=True,
        )
        SourceTab.objects.create(
            google_source=sheet_source,
            data_type=self.data_type,
            tab_name="Suivi",
            header_row=1,
            active=True,
        )
        with patch(
            "imports_app.ingestion.read_sheet_values",
            return_value={"values": [["plant_code", "area"], ["P-002", 4]]},
        ) as read_sheet:
            result = collect_configured_sources(self.user, GoogleSourceType.GOOGLE_SHEET)

        self.assertEqual(result["sessions_created"], 1)
        read_sheet.assert_called_once()
        self.assertIn("bondy-sheet-id", read_sheet.call_args.args)
        session = ImportSession.objects.get()
        self.assertEqual(session.google_source, sheet_source)
        self.assertEqual(session.rows.get().raw_data["plant_code"], "P-002")
