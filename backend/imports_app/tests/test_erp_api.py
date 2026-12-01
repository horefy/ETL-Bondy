import json
from unittest.mock import MagicMock, patch
from urllib.error import URLError

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from imports_app.domain_models import DataType, FieldMapping, PortalUser, ValueType
from imports_app.models import ImportRow, ImportSession, IntegrationLog


@override_settings(
    ERP_API_BASE_URL="https://erp.example.test",
    ERP_API_TOKEN="test-erp-token",
)
class ERPApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="operator@bondy.earth",
            email="operator@bondy.earth",
        )
        PortalUser.objects.create(
            last_name="Operator",
            email=self.user.email,
            role="ADMIN",
        )
        self.data_type = DataType.objects.create(
            code="agro_plantations",
            name="Plantations Green",
            department="GREEN",
            erp_target_table="agro_plantations",
            erp_endpoint="agro_plantations",
            integration_order=1,
            active=True,
        )
        FieldMapping.objects.create(
            data_type=self.data_type,
            source_column="code",
            target_field="plant_code",
            value_type=ValueType.TEXT,
            required=True,
            version=1,
            active=True,
        )
        self.session = ImportSession.objects.create(
            file_name="plantations.xlsx",
            source_reference="google-file:revision-1",
            department="REFORESTATION",
            status="VALIDATED",
            total_rows=2,
            data_type=self.data_type,
            created_by=self.user,
        )
        self.validated_row = ImportRow.objects.create(
            session=self.session,
            row_number=2,
            raw_data={"code": "P-001"},
            normalized_data={"plant_code": "P-001"},
            status=ImportRow.RowStatus.VALIDATED,
        )
        ImportRow.objects.create(
            session=self.session,
            row_number=3,
            raw_data={"code": ""},
            normalized_data={},
            status=ImportRow.RowStatus.REJECTED,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_pushes_only_validated_rows_and_archives_erp_identifier(self):
        response_mock = MagicMock()
        response_mock.__enter__.return_value = response_mock
        response_mock.status = 200
        response_mock.read.return_value = b'{"id":"erp-123"}'
        schema = {
            "connected": True,
            "models": [{
                "table": "agro_plantations",
                "fields": [{
                    "name": "plant_code",
                    "column": "plant_code",
                    "type": "String",
                    "kind": "scalar",
                }],
            }],
            "database": {
                "tables": [{
                    "name": "agro_plantations",
                    "columns": [{"name": "plant_code"}],
                }],
            },
        }
        with (
            patch("imports_app.erp_service.get_erp_schema", return_value=schema),
            patch("imports_app.erp_service.request.urlopen", return_value=response_mock) as urlopen,
        ):
            response = self.client.post("/api/erp/reforestation/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["sent"], 1)
        self.assertEqual(response.data["errors"], 0)
        self.assertEqual(urlopen.call_count, 1)
        outbound_request = urlopen.call_args.args[0]
        payload = json.loads(outbound_request.data.decode("utf-8"))
        self.assertEqual(payload["data"], {"plant_code": "P-001"})
        self.assertEqual(payload["source"]["row_number"], 2)
        self.assertEqual(
            outbound_request.get_header("X-api-key"),
            "test-erp-token",
        )
        self.assertEqual(
            outbound_request.get_header("Idempotency-key"),
            payload["idempotency_key"],
        )
        self.validated_row.refresh_from_db()
        self.assertEqual(self.validated_row.status, ImportRow.RowStatus.INTEGRATED)
        self.assertEqual(
            IntegrationLog.objects.get(row=self.validated_row).erp_id,
            "erp-123",
        )
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, "VALIDATED")

    def test_failed_delivery_is_logged_and_row_remains_retryable(self):
        with patch(
            "imports_app.erp_service.request.urlopen",
            side_effect=URLError("connection failed"),
        ):
            response = self.client.post("/api/erp/reforestation/")

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.data["sent"], 0)
        self.assertEqual(response.data["errors"], 1)
        self.validated_row.refresh_from_db()
        self.assertEqual(self.validated_row.status, ImportRow.RowStatus.VALIDATED)
        log = IntegrationLog.objects.get(row=self.validated_row)
        self.assertEqual(log.status, IntegrationLog.LogStatus.ERROR)

    def test_file_destination_can_be_selected_and_reprocessed_from_integration_page(self):
        another_type = DataType.objects.create(
            code="agro_plantations_monitoring",
            name="Suivi plantations",
            department="GREEN",
            erp_target_table="agro_plantations_monitoring",
            erp_endpoint="agro_plantations_monitoring",
            integration_order=2,
            active=True,
        )
        from imports_app.domain_models import FieldMapping, ValueType

        FieldMapping.objects.create(
            data_type=another_type,
            source_column="code",
            target_field="plant_code",
            value_type=ValueType.TEXT,
            required=True,
            version=1,
            active=True,
        )
        schema = {
            "supported_forms": ["agro_plantations_monitoring"],
            "supported_destinations": [{
                "code": "agro_plantations_monitoring",
                "department": "GREEN",
                "section": "Gestion des plantations",
                "name": "Suivi plantations",
                "target_table": "agro_plantations_monitoring",
                "actual_table_found": True,
            }],
            "models": [],
            "database": {"tables": []},
        }
        with (
            patch("imports_app.views.get_erp_schema", return_value=schema),
            patch(
                "imports_app.views.process_session",
                return_value={"rows_processed": 1, "rows_valid": 1, "rows_in_error": 0, "rows_for_review": 0},
            ) as process,
        ):
            response = self.client.patch(
                f"/api/erp/reforestation/eligible/{self.session.pk}/",
                {"data_type_id": str(another_type.pk)},
                format="json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["target_table"], "agro_plantations_monitoring")
        self.assertTrue(response.data["mapping_configured"])
        self.session.refresh_from_db()
        self.assertEqual(self.session.data_type_id, another_type.pk)
        process.assert_called_once()

    def test_processed_files_can_be_added_to_integration_from_available_endpoint(self):
        available_session = ImportSession.objects.create(
            file_name="processed-but-unlisted.xlsx",
            source_reference="google-file:processed-unlisted",
            department="REFORESTATION",
            status="VALIDATED",
            total_rows=1,
            data_type=self.data_type,
            excluded_from_erp=False,
            created_by=self.user,
        )
        ImportRow.objects.create(
            session=available_session,
            row_number=2,
            raw_data={"code": "P-100"},
            normalized_data={"plant_code": "P-100"},
            status=ImportRow.RowStatus.VALIDATED,
        )
        response = self.client.get(
            "/api/erp/reforestation/eligible/?available=1",
        )

        self.assertEqual(response.status_code, 200)
        available_ids = {file["session_id"] for file in response.data["files"]}
        self.assertIn(available_session.pk, available_ids)

        response = self.client.post(
            f"/api/erp/reforestation/eligible/{available_session.pk}/",
            {},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("ajouté", response.data["detail"])

    def test_integration_can_centralize_only_the_selected_configured_file(self):
        other_session = ImportSession.objects.create(
            file_name="other-plantations.xlsx",
            source_reference="google-file:revision-2",
            department="REFORESTATION",
            status="VALIDATED",
            total_rows=1,
            data_type=self.data_type,
            created_by=self.user,
        )
        other_row = ImportRow.objects.create(
            session=other_session,
            row_number=2,
            raw_data={"code": "P-002"},
            normalized_data={"plant_code": "P-002"},
            status=ImportRow.RowStatus.VALIDATED,
        )
        response_mock = MagicMock()
        response_mock.__enter__.return_value = response_mock
        response_mock.status = 200
        response_mock.read.return_value = b'{"id":"erp-P-001"}'
        schema = {
            "connected": True,
            "models": [{"table": "agro_plantations", "fields": [{"name": "plant_code", "column": "plant_code", "type": "String", "kind": "scalar"}]}],
            "database": {"tables": [{"name": "agro_plantations", "columns": [{"name": "plant_code"}]}]},
        }
        with (
            patch("imports_app.erp_service.get_erp_schema", return_value=schema),
            patch("imports_app.erp_service.request.urlopen", return_value=response_mock) as urlopen,
        ):
            response = self.client.post(
                "/api/erp/reforestation/",
                {"session_ids": [self.session.pk]},
                format="json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["sent"], 1)
        self.assertEqual(urlopen.call_count, 1)
        self.validated_row.refresh_from_db()
        other_row.refresh_from_db()
        self.assertEqual(self.validated_row.status, ImportRow.RowStatus.INTEGRATED)
        self.assertEqual(other_row.status, ImportRow.RowStatus.VALIDATED)

    def test_production_configuration_rejects_plain_http(self):
        with (
            override_settings(DEBUG=False, ERP_API_BASE_URL="http://erp.example.test"),
            patch("imports_app.erp_service.request.urlopen") as urlopen,
        ):
            response = self.client.post("/api/erp/reforestation/")

        self.assertEqual(response.status_code, 503)
        urlopen.assert_not_called()
        self.validated_row.refresh_from_db()
        self.assertEqual(self.validated_row.status, ImportRow.RowStatus.VALIDATED)


@override_settings(ERP_PULL_API_TOKEN="test-pull-token")
class ERPQueueApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION="Bearer test-pull-token")
        self.green_type = DataType.objects.create(
            code="GREEN_QUEUE_TEST",
            name="Green queue",
            department="GREEN",
            erp_target_table="Plantations",
            erp_endpoint="/api/plantations/",
            integration_order=5,
            active=True,
        )
        self.blue_type = DataType.objects.create(
            code="BLUE_QUEUE_TEST",
            name="Blue queue",
            department="BLUE",
            erp_target_table="Mangroves",
            erp_endpoint="/api/mangroves/",
            integration_order=1,
            active=True,
        )
        self.green_session = ImportSession.objects.create(
            file_name="green.xlsx",
            department="REFORESTATION",
            status="VALIDATED",
            total_rows=1,
            data_type=self.green_type,
        )
        self.green_row = ImportRow.objects.create(
            session=self.green_session,
            row_number=2,
            raw_data={"source": "raw"},
            normalized_data={"plant_code": "G-001"},
            status=ImportRow.RowStatus.VALIDATED,
        )
        self.blue_session = ImportSession.objects.create(
            file_name="blue.xlsx",
            department="MANGROVE",
            status="VALIDATED",
            total_rows=1,
            data_type=self.blue_type,
        )
        self.blue_row = ImportRow.objects.create(
            session=self.blue_session,
            row_number=2,
            raw_data={"mangrove_code": "B-001"},
            normalized_data={"mangrove_code": "B-001"},
            status=ImportRow.RowStatus.VALIDATED,
        )

    def test_workspace_queue_selects_its_table_and_returns_one_validated_row(self):
        green_response = self.client.get("/api/erp/reforestation/queue/")
        blue_response = self.client.get("/api/erp/mangrove/queue/")

        self.assertEqual(green_response.status_code, 200)
        self.assertEqual(green_response.data["department"], "GREEN")
        self.assertEqual(green_response.data["row_id"], self.green_row.pk)
        self.assertEqual(green_response.data["target_table"], "Plantations")
        self.assertEqual(green_response.data["data_type"], self.green_type.code)
        self.assertEqual(green_response.data["data"], {"plant_code": "G-001"})
        self.assertTrue(green_response.data["idempotency_key"])
        self.assertEqual(green_response.data["source"]["row_number"], 2)
        self.assertEqual(blue_response.data["department"], "BLUE")
        self.assertEqual(blue_response.data["row_id"], self.blue_row.pk)
        self.assertEqual(blue_response.data["target_table"], "Mangroves")

    def test_acknowledgement_integrates_row_and_is_idempotent(self):
        url = "/api/erp/reforestation/queue/acknowledge/"
        payload = {"row_id": self.green_row.pk, "erp_id": "erp-G-001"}
        first_response = self.client.post(url, payload, format="json")
        repeated_response = self.client.post(url, payload, format="json")

        self.assertEqual(first_response.status_code, 200)
        self.assertFalse(first_response.data["already_confirmed"])
        self.assertEqual(repeated_response.status_code, 200)
        self.assertTrue(repeated_response.data["already_confirmed"])
        self.green_row.refresh_from_db()
        self.assertEqual(self.green_row.status, ImportRow.RowStatus.INTEGRATED)
        integration_log = IntegrationLog.objects.get(row=self.green_row)
        self.assertEqual(integration_log.erp_id, "erp-G-001")
        self.assertEqual(integration_log.target_table, "Plantations")
        next_response = self.client.get("/api/erp/reforestation/queue/")
        self.assertFalse(next_response.data["available"])

    def test_queue_requires_the_configured_bearer_token(self):
        self.client.credentials()
        response = self.client.get("/api/erp/reforestation/queue/")

        self.assertEqual(response.status_code, 401)

    def test_queue_rejects_an_invalid_row_id_during_acknowledgement(self):
        response = self.client.post(
            "/api/erp/reforestation/queue/acknowledge/",
            {"row_id": "not-a-number"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)

    @override_settings(ERP_PULL_API_TOKEN="")
    def test_queue_returns_service_unavailable_when_token_is_not_configured(self):
        response = self.client.get("/api/erp/reforestation/queue/")

        self.assertEqual(response.status_code, 503)
