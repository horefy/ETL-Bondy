import json
import logging
import os
import secrets
import csv
import io
from collections import defaultdict
from django.db import transaction
from django.db.models import Count, Q
from urllib import error as url_error, parse, request as request_module

from django.conf import settings
from django.utils import timezone
from datetime import timedelta
from openpyxl import Workbook

from django.contrib.auth import login, logout
from django.contrib.auth.models import User
from django.http import HttpResponse, HttpResponseRedirect
from django.middleware.csrf import get_token

from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import (
    AIProviderConfiguration, Department, ImportRow, ImportSession, IntegrationLog, ProcessingExecution,
    SessionStatus,
)
from .permissions import RolePermission, get_user_role
from .serializers import ImportRowSerializer, ImportSessionSerializer, IntegrationLogSerializer
from .domain_models import (
    AuthType, GoogleAccount, GoogleAccountStatus, PortalUser, UserRole,
    GoogleSource, GoogleSourceType, SourceTab, SourceTriggerMode, Synchronization, SyncTrigger, SyncStatus,
    ImportJob, ImportStatus, ImportedRow, ImportedRowStatus,
    DataType, FieldMapping, ValueType,
    ValidationRule, RuleType, RuleSeverity,
    Processing, ProcessingMode, ProcessingStatus,
    NormalizedData, NormalizedDataStatus,
    Control, ControlSeverity,
    Validation, ValidationStatus,
)
from .google_service import (
    _encode as encrypt_google_token,
    get_drive_file, get_google_account_for_user, read_sheet_values,
)
from .ingestion import (
    auto_collect_and_process,
    collect_configured_sources,
    discover_drive_folders,
    discover_google_files,
    ensure_generic_import_types,
    ensure_green_erp_data_types,
    ensure_blue_erp_data_types,
    GREEN_ERP_IMPORT_TYPES,
    GREEN_ERP_FORM_TABLES,
    GREEN_ERP_SECTION_BY_FORM,
    BLUE_ERP_IMPORT_TYPES,
    BLUE_ERP_FORM_TABLES,
    ERP_FORM_SECTION_BY_CODE,
    erp_form_for_data_type,
    is_generic_import_type,
    import_discovered_file,
    process_session,
)
from .erp_service import (
    ERPConfigurationError,
    ERPDeliveryError,
    deliver_validated_rows,
    get_erp_schema,
    validate_erp_configuration,
)

logger = logging.getLogger(__name__)


def _compatible_erp_mapping_types(field):
    if field.get("kind") == "object" or field.get("list"):
        return {ValueType.JSON}
    field_type = str(field.get("type", "")).lower()
    return {
        "int": {ValueType.INTEGER},
        "bigint": {ValueType.INTEGER},
        "float": {ValueType.DECIMAL},
        "decimal": {ValueType.DECIMAL},
        "boolean": {ValueType.BOOLEAN},
        "datetime": {ValueType.DATE},
        "json": {ValueType.JSON},
        "string": {ValueType.TEXT},
    }.get(field_type, {ValueType.TEXT} if field.get("kind") == "enum" else None)


def _erp_destinations_from_schema(schema):
    """Return ERP-supported forms joined to real tables from the REST schema."""
    if not isinstance(schema, dict):
        return []
    tables = schema.get("database", {}).get("tables", [])
    tables_by_name = {
        str(table.get("name", "")).casefold(): table
        for table in tables
        if table.get("name")
    }
    supported_forms = set(schema.get("supported_forms", []))
    destinations = schema.get("supported_destinations")
    if not isinstance(destinations, list):
        destinations = [
            {"code": code, "name": name, "target_table": table, "department": "GREEN",
             "section": GREEN_ERP_SECTION_BY_FORM.get(code, "Autres")}
            for code, name, table in GREEN_ERP_IMPORT_TYPES
        ] + [
            {"code": code, "name": name, "target_table": table, "department": "BLUE", "section": section}
            for code, name, table, section in BLUE_ERP_IMPORT_TYPES
        ]
    result = []
    for destination in destinations:
        if not isinstance(destination, dict):
            continue
        code = str(destination.get("code", ""))
        target_table = str(destination.get("target_table", ""))
        department = destination.get("department")
        if not code or not target_table or department not in {"GREEN", "BLUE"}:
            continue
        if supported_forms and code not in supported_forms:
            continue
        actual_table = tables_by_name.get(target_table.casefold())
        # Prefer the live INFORMATION_SCHEMA result over stale metadata from a cache.
        table_found = bool(actual_table) if tables_by_name else bool(destination.get("actual_table_found", True))
        result.append({
            **destination,
            "code": code,
            "target_table": actual_table.get("name", target_table) if actual_table else target_table,
            "department": department,
            "actual_table_found": table_found,
        })
    return result


def _erp_destination_for_form(schema, form_code, department):
    return next((
        item for item in _erp_destinations_from_schema(schema)
        if item["code"] == form_code and item["department"] == department
        and item.get("actual_table_found")
    ), None)


def _create_processing_execution(
    *,
    user,
    department,
    started_at,
    source_files,
    result,
    session_ids=None,
):
    completed_at = timezone.now()
    session_ids = session_ids or []
    sessions = list(
        ImportSession.objects.filter(pk__in=session_ids).select_related("data_type")
    )
    details = []
    for session in sessions:
        anomalies = []
        for row in session.rows.filter(
            status__in=[ImportRow.RowStatus.REJECTED, ImportRow.RowStatus.IN_REVIEW]
        ):
            message = row.validation_message
            affected_columns = [
                column for column in dict.fromkeys(
                    [*row.raw_data.keys(), *row.normalized_data.keys()]
                )
                if column and str(column) in message
            ]
            anomalies.append({
                "row_number": row.row_number,
                "status": row.status,
                "message": message,
                "columns": affected_columns,
                "raw_data": row.raw_data,
                "normalized_data": row.normalized_data,
                "erp_references": list(
                    row.integration_logs.exclude(erp_id="")
                    .values_list("erp_id", flat=True)
                ),
            })
        details.append({
            "session_id": session.pk,
            "file_name": session.file_name,
            "idempotency_reference": session.source_reference,
            "department": session.department,
            "data_type": session.data_type.name if session.data_type else None,
            "status": session.status,
            "total_rows": session.total_rows,
            "validated_rows": session.validated_rows,
            "error_rows": session.error_rows,
            "review_rows": session.review_rows,
            "anomalies": anomalies,
            "erp_references": list(
                session.integration_logs.exclude(erp_id="")
                .values_list("erp_id", flat=True)
                .distinct()
            ),
        })

    outcome = result.get("outcome")
    if outcome == "error":
        execution_status = ProcessingExecution.ExecutionStatus.FAILED
    elif result.get("errors"):
        execution_status = ProcessingExecution.ExecutionStatus.PARTIAL
    elif (
        result.get("unclassified")
        or result.get("rows_in_error")
        or result.get("rows_for_review")
        or any(item["error_rows"] or item["review_rows"] for item in details)
    ):
        execution_status = ProcessingExecution.ExecutionStatus.NEEDS_REVIEW
    else:
        execution_status = ProcessingExecution.ExecutionStatus.SUCCEEDED

    summary = {
        "execution_type": result.get("execution_type", "AUTOMATIC_COLLECTION"),
        "files_selected": len(source_files),
        "files_scanned": result.get("files_scanned", 0),
        "sessions_created": result.get("sessions_created", len(sessions)),
        "rows_processed": result.get("rows_processed", 0),
        "rows_sent": result.get("rows_sent", 0),
        "rows_cleaned": result.get("rows_cleaned", 0),
        "rows_flagged": result.get("rows_flagged", 0),
        "rows_in_error": result.get("rows_in_error", 0),
        "rows_for_review": result.get("rows_for_review", 0),
        "unclassified_files": result.get("unclassified", 0),
        "errors": result.get("errors", 0),
        "erp_status": result.get("erp_status", "NOT_CONFIGURED"),
        "duration_seconds": round((completed_at - started_at).total_seconds(), 2),
    }
    execution = ProcessingExecution.objects.create(
        department=Department.MANGROVE if department == "BLUE" else Department.REFORESTATION,
        status=execution_status,
        source_files=source_files,
        summary=summary,
        details=details,
        warnings=result.get("warnings", []),
        started_at=started_at,
        completed_at=completed_at,
        created_by=user,
    )
    return {
        "id": str(execution.pk),
        "department": department,
        "status": execution.status,
        "started_at": execution.started_at,
        "completed_at": execution.completed_at,
        "summary": summary,
        "source_files": source_files,
        "details": details,
        "warnings": execution.warnings,
    }


class GoogleAuthMixin:
    allowed_email_domain = "bondy.earth"

    @classmethod
    def frontend_url(cls):
        return os.environ.get("FRONTEND_PUBLIC_URL", "http://127.0.0.1:5173").rstrip("/")

    @classmethod
    def frontend_error(cls, message, request=None):
        if request is not None:
            logout(request)
        query = parse.urlencode({"auth_error": message})
        response = HttpResponseRedirect(f"{cls.frontend_url()}/?{query}")
        if request is not None:
            response.delete_cookie(
                settings.SESSION_COOKIE_NAME,
                path=settings.SESSION_COOKIE_PATH,
                domain=settings.SESSION_COOKIE_DOMAIN,
                samesite=settings.SESSION_COOKIE_SAMESITE,
            )
            response.delete_cookie(
                settings.CSRF_COOKIE_NAME,
                path=settings.CSRF_COOKIE_PATH,
                domain=settings.CSRF_COOKIE_DOMAIN,
                samesite=settings.CSRF_COOKIE_SAMESITE,
            )
        return response


class GoogleLoginView(APIView, GoogleAuthMixin):
    permission_classes = []

    def get(self, request):
        client_id = os.environ.get("GOOGLE_CLIENT_ID", "")
        redirect_uri = os.environ.get("GOOGLE_REDIRECT_URI", "")
        if not client_id or not redirect_uri:
            logger.error("Google OAuth login requested without GOOGLE_CLIENT_ID or GOOGLE_REDIRECT_URI.")
            return Response(
                {"detail": "La connexion Google n'est pas configurée. Vérifiez GOOGLE_CLIENT_ID et GOOGLE_REDIRECT_URI dans backend/.env."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        link_account = request.GET.get("link") == "1"
        linked_email = ""
        if link_account:
            if not request.user.is_authenticated:
                return self.frontend_error(
                    "Reconnectez-vous au portail avant de renouveler l'autorisation Google.",
                    request=request,
                )
            linked_email = request.user.email.strip().lower()
            logout(request)

        state = secrets.token_urlsafe(32)
        request.session["google_oauth_state"] = state
        request.session["google_oauth_link_email"] = linked_email
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile https://www.googleapis.com/auth/drive.readonly https://www.googleapis.com/auth/spreadsheets.readonly https://www.googleapis.com/auth/gmail.readonly",
            "state": state,
            "access_type": "offline",
            "prompt": "consent select_account" if link_account else "select_account",
            "hd": self.allowed_email_domain,
        }
        return HttpResponseRedirect("https://accounts.google.com/o/oauth2/v2/auth?" + parse.urlencode(params))


class GoogleCallbackView(APIView, GoogleAuthMixin):
    permission_classes = []

    def get(self, request):
        error = request.GET.get("error")
        if error:
            return self.frontend_error("Connexion Google annulée.", request=request)

        state = request.GET.get("state", "")
        saved_state = request.session.pop("google_oauth_state", "")
        code = request.GET.get("code", "")
        if not state or not secrets.compare_digest(state, saved_state):
            return self.frontend_error("Session de connexion invalide. Relancez la connexion.", request=request)
        if not code:
            return self.frontend_error("Code Google absent.", request=request)

        client_id = os.environ.get("GOOGLE_CLIENT_ID", "")
        client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "")
        redirect_uri = os.environ.get("GOOGLE_REDIRECT_URI", "")
        if not client_id or not client_secret or not redirect_uri:
            logger.error("Google OAuth callback received with incomplete server configuration.")
            return self.frontend_error(
                "Configuration Google incomplète. Vérifiez les identifiants OAuth du serveur.",
                request=request,
            )

        try:
            token_payload = parse.urlencode({
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            }).encode()
            token_request = request_module.Request("https://oauth2.googleapis.com/token", data=token_payload, method="POST")
            token_request.add_header("Content-Type", "application/x-www-form-urlencoded")
            with request_module.urlopen(token_request, timeout=15) as response:
                tokens = json.loads(response.read().decode("utf-8"))
            access_token = tokens.get("access_token")
            if not access_token:
                logger.warning("Google OAuth token response did not contain an access token.")
                return self.frontend_error("Google n'a pas fourni de jeton d'accès.", request=request)

            user_request = request_module.Request("https://openidconnect.googleapis.com/v1/userinfo")
            user_request.add_header("Authorization", f"Bearer {access_token}")
            with request_module.urlopen(user_request, timeout=15) as response:
                google_user = json.loads(response.read().decode("utf-8"))
        except (url_error.URLError, TimeoutError, json.JSONDecodeError, KeyError) as error:
            logger.warning("Google OAuth verification failed: %s", error.__class__.__name__)
            return self.frontend_error("Impossible de vérifier le compte Google. Réessayez.", request=request)

        email = str(google_user.get("email", "")).strip().lower()
        verified = google_user.get("email_verified") is True
        domain = email.rsplit("@", 1)[-1] if "@" in email else ""
        if not verified or domain != self.allowed_email_domain:
            return self.frontend_error("Accès réservé aux comptes professionnels @bondy.earth.", request=request)

        linked_email = request.session.pop("google_oauth_link_email", "")
        if linked_email and email != linked_email:
            return self.frontend_error(
                "Le compte Google autorisé ne correspond pas au compte connecté au portail. "
                "Recommencez avec la même adresse professionnelle.",
                request=request,
            )

        subject = str(google_user.get("sub", ""))
        if not subject:
            return self.frontend_error("Identifiant Google absent.", request=request)

        if GoogleAccount.objects.filter(gmail_email=email).exclude(google_user_id=subject).exists():
            logger.warning("Google OAuth email is already linked to a different Google subject.")
            return self.frontend_error(
                "Ce compte Google est déjà associé à un autre identifiant. Contactez un administrateur.",
                request=request,
            )

        user, created = User.objects.get_or_create(
            username=email,
            defaults={
                "email": email,
                "first_name": str(google_user.get("given_name", "")),
                "last_name": str(google_user.get("family_name", "")),
            },
        )
        if not created:
            user.email = email
            user.first_name = str(google_user.get("given_name", ""))
            user.last_name = str(google_user.get("family_name", ""))
        if created:
            user.set_unusable_password()
        if not user.is_active:
            return self.frontend_error("Ce compte est désactivé. Contactez un administrateur.", request=request)
        user.save()

        portal_user = PortalUser.objects.filter(email=email).first()
        role = UserRole.ADMIN if user.is_superuser or user.is_staff else (
            portal_user.role if portal_user else (
                request.session.get("bondy_portal_role", UserRole.READER)
                if linked_email else UserRole.READER
            )
        )
        role = {
            "VIEWER": UserRole.READER,
            "VALIDATOR": UserRole.VALIDATOR,
            "OPERATOR": UserRole.OPERATOR,
        }.get(role, role)
        PortalUser.objects.update_or_create(
            email=email,
            defaults={"last_name": str(google_user.get("family_name", "")) or email.split("@")[0], "role": role},
        )
        access_token = tokens.get("access_token")
        refresh_token = tokens.get("refresh_token")
        expires_in = tokens.get("expires_in")
        token_expires_at = None
        if expires_in:
            token_expires_at = timezone.now() + timedelta(seconds=int(expires_in))

        existing_account = GoogleAccount.objects.filter(google_user_id=subject).first()
        stored_refresh_token = encrypt_google_token(refresh_token) if refresh_token else (
            existing_account.encrypted_refresh_token if existing_account else None
        )
        GoogleAccount.objects.update_or_create(
            google_user_id=subject,
            defaults={
                "gmail_email": email,
                "auth_type": AuthType.OAUTH,
                "status": GoogleAccountStatus.ACTIVE,
                "encrypted_access_token": encrypt_google_token(access_token),
                "encrypted_refresh_token": stored_refresh_token,
                "token_expires_at": token_expires_at,
            },
        )
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        request.session["bondy_portal_role"] = role
        return HttpResponseRedirect(f"{self.frontend_url()}/")


class AuthMeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        role = get_user_role(request)
        return Response({
            "authenticated": True,
            "email": request.user.email,
            "name": request.user.get_full_name() or request.user.username,
            "role": role,
            "csrf_token": get_token(request),
        })


class GoogleLogoutView(APIView):
    permission_classes = []

    @staticmethod
    def clear_auth_cookies(response):
        response.delete_cookie(
            settings.SESSION_COOKIE_NAME,
            path=settings.SESSION_COOKIE_PATH,
            domain=settings.SESSION_COOKIE_DOMAIN,
            samesite=settings.SESSION_COOKIE_SAMESITE,
        )
        response.delete_cookie(
            settings.CSRF_COOKIE_NAME,
            path=settings.CSRF_COOKIE_PATH,
            domain=settings.CSRF_COOKIE_DOMAIN,
            samesite=settings.CSRF_COOKIE_SAMESITE,
        )
        return response

    def post(self, request):
        logout(request)
        return self.clear_auth_cookies(Response({"authenticated": False}))

    def get(self, request):
        logout(request)
        return self.clear_auth_cookies(
            HttpResponseRedirect(f"{GoogleAuthMixin.frontend_url()}/")
        )


class DashboardView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        department = request.query_params.get("department")
        department_sessions = {
            "BLUE": Department.MANGROVE,
            "GREEN": Department.REFORESTATION,
        }
        if department is not None and department not in department_sessions:
            return Response(
                {"detail": "Le département doit être BLUE ou GREEN."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        sessions = ImportSession.objects.all()
        rows = ImportRow.objects.all()
        if department:
            sessions = sessions.filter(department=department_sessions[department])
            rows = rows.filter(session__department=department_sessions[department])
        return Response({
            "sessions_in_progress": sessions.filter(status__in=[SessionStatus.PENDING, SessionStatus.PROCESSING, SessionStatus.IN_REVIEW]).count(),
            "validated_rows": rows.filter(status=ImportRow.RowStatus.VALIDATED).count(),
            "error_rows": rows.filter(status=ImportRow.RowStatus.REJECTED).count(),
            "integrated_rows": rows.filter(status=ImportRow.RowStatus.INTEGRATED).count(),
            "department": department,
            "recent_sessions": ImportSessionSerializer(sessions.order_by("-created_at")[:3], many=True).data,
            "recent_alerts": [],
        })


class ImportSessionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ImportSession.objects.all().select_related("google_source").prefetch_related("rows")
    serializer_class = ImportSessionSerializer
    permission_classes = [RolePermission]

    def get_queryset(self):
        sessions = ImportSession.objects.all().select_related("google_source").prefetch_related("rows")
        department = self.request.query_params.get("department")
        department_sessions = {
            "BLUE": Department.MANGROVE,
            "GREEN": Department.REFORESTATION,
        }
        if department is None:
            return sessions
        if department not in department_sessions:
            raise ValidationError("Le département de traitement doit être BLUE ou GREEN.")
        return sessions.filter(department=department_sessions[department])

    @action(detail=False, methods=["post"], parser_classes=[MultiPartParser, FormParser], url_path="upload")
    def upload(self, request):
        return Response(
            {"detail": "Les fichiers locaux ne sont pas acceptés. Configurez une source Google Drive, Sheets ou Gmail."},
            status=status.HTTP_403_FORBIDDEN,
        )

    @action(detail=False, methods=["post"], url_path="sync")
    def sync(self, request):
        result = collect_configured_sources(request.user)
        return _collection_response(result)

    @action(detail=True, methods=["get"], url_path="rows")
    def rows(self, request, pk=None):
        session = self.get_object()
        rows = session.rows.all()
        if request.query_params.get("anomalies") == "1":
            rows = rows.filter(
                status__in=[ImportRow.RowStatus.IN_REVIEW, ImportRow.RowStatus.REJECTED]
            )
        return Response(ImportRowSerializer(rows, many=True).data)


class ImportRowViewSet(viewsets.ModelViewSet):
    queryset = ImportRow.objects.select_related("session")
    serializer_class = ImportRowSerializer
    permission_classes = [RolePermission]
    http_method_names = ["get", "patch", "head", "options"]

    def partial_update(self, request, *args, **kwargs):
        row = self.get_object()
        role = get_user_role(request)
        if not request.user.is_superuser and role not in {"ADMIN", "VALIDATOR"}:
            return Response({"detail": "Votre rôle ne permet pas de valider ou modifier des lignes."}, status=status.HTTP_403_FORBIDDEN)
        row.status = request.data.get("status", row.status)
        if row.status not in ImportRow.RowStatus.values:
            return Response({"detail": "Statut de ligne invalide."}, status=status.HTTP_400_BAD_REQUEST)
        if "normalized_data" in request.data:
            row.normalized_data = request.data["normalized_data"]
        if "validation_message" in request.data:
            row.validation_message = request.data["validation_message"]
        row.save()
        return Response(self.get_serializer(row).data)


class IntegrationLogViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = IntegrationLogSerializer
    permission_classes = [RolePermission]

    def get_queryset(self):
        logs = IntegrationLog.objects.select_related("row")
        department = self.request.query_params.get("department")
        department_sessions = {
            "BLUE": Department.MANGROVE,
            "GREEN": Department.REFORESTATION,
        }
        if department is None:
            return logs
        if department not in department_sessions:
            raise ValidationError("Le département de traitement doit être BLUE ou GREEN.")
        return logs.filter(department=department_sessions[department])


def _collection_response(result):
    if result["errors"] and not result["sources_checked"]:
        code = status.HTTP_400_BAD_REQUEST
    elif result["errors"]:
        code = status.HTTP_502_BAD_GATEWAY
    elif not result["sources_checked"] and result.get("outcome") != "no_due_sources":
        code = status.HTTP_409_CONFLICT
    else:
        code = status.HTTP_200_OK
    return Response(result, status=code)


class ERPValidatedFilesView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, department, session_id=None):
        if session_id is not None:
            return Response(
                {"detail": "Cette route accepte uniquement le retrait du fichier."},
                status=status.HTTP_405_METHOD_NOT_ALLOWED,
            )
        role = get_user_role(request)
        if not request.user.is_superuser and role not in {"ADMIN", "OPERATOR"}:
            return Response(
                {"detail": "Votre rôle ne permet pas de consulter les fichiers destinés à l’ERP."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if department not in {Department.MANGROVE.lower(), Department.REFORESTATION.lower()}:
            return Response({"detail": "Département invalide."}, status=status.HTTP_400_BAD_REQUEST)

        workspace_department = (
            Department.MANGROVE if department == Department.MANGROVE.lower()
            else Department.REFORESTATION
        )
        try:
            erp_schema = get_erp_schema()
        except (ERPConfigurationError, ERPDeliveryError):
            erp_schema = None
        if request.query_params.get("available") == "1":
            available_sessions = (
                ImportSession.objects.filter(
                    department=workspace_department,
                    rows__isnull=False,
                )
                .select_related("data_type")
                .annotate(
                    validated_count=Count("rows", filter=Q(rows__status=ImportRow.RowStatus.VALIDATED)),
                    rejected_count=Count("rows", filter=Q(rows__status=ImportRow.RowStatus.REJECTED)),
                    review_count=Count("rows", filter=Q(rows__status=ImportRow.RowStatus.IN_REVIEW)),
                )
                .exclude(status=SessionStatus.INTEGRATED)
                .exclude(rows__status=ImportRow.RowStatus.INTEGRATED)
                .distinct()
                .order_by("-created_at")
            )
            available_files = []
            for session in available_sessions:
                erp_form = erp_form_for_data_type(session.data_type) if session.data_type else ""
                available_files.append({
                    "session_id": session.pk,
                    "data_type_id": str(session.data_type_id or ""),
                    "file_name": session.file_name,
                    "created_at": session.created_at,
                    "total_rows": session.total_rows,
                    "validated_rows": session.validated_count,
                    "rejected_rows": session.rejected_count,
                    "review_rows": session.review_count,
                    "data_type": session.data_type.name if session.data_type else "",
                    "target_table": session.data_type.erp_target_table if session.data_type else "",
                    "erp_form": erp_form,
                    "section": ERP_FORM_SECTION_BY_CODE.get(erp_form, "Autres"),
                    "mapping_count": session.data_type.mappings.filter(active=True).count() if session.data_type else 0,
                    "mapping_configured": bool(session.data_type and session.data_type.mappings.filter(active=True).exists()),
                    "excluded_from_erp": session.excluded_from_erp,
                })
            return Response({"files": available_files})

        excluded = request.query_params.get("excluded") == "1"
        sessions = (
            ImportSession.objects.filter(
                department=workspace_department,
                excluded_from_erp=excluded,
                rows__status__in=[
                    ImportRow.RowStatus.VALIDATED,
                    ImportRow.RowStatus.REJECTED,
                    ImportRow.RowStatus.IN_REVIEW,
                ],
            )
            .select_related("data_type")
            .annotate(
                validated_count=Count(
                    "rows",
                    filter=Q(rows__status=ImportRow.RowStatus.VALIDATED),
                ),
                rejected_count=Count(
                    "rows",
                    filter=Q(rows__status=ImportRow.RowStatus.REJECTED),
                ),
                review_count=Count(
                    "rows",
                    filter=Q(rows__status=ImportRow.RowStatus.IN_REVIEW),
                ),
            )
            .distinct()
            .order_by("-created_at")
        )
        files = []
        for session in sessions:
            erp_form = erp_form_for_data_type(session.data_type) if session.data_type else ""
            destination = _erp_destination_for_form(
                erp_schema,
                erp_form,
                "BLUE" if workspace_department == Department.MANGROVE else "GREEN",
            ) if erp_schema and erp_form else None
            mapping_count = session.data_type.mappings.filter(active=True).count() if session.data_type else 0
            files.append({
                "session_id": session.pk,
                "data_type_id": str(session.data_type_id or ""),
                "file_name": session.file_name,
                "created_at": session.created_at,
                "total_rows": session.total_rows,
                "validated_rows": session.validated_count,
                "rejected_rows": session.rejected_count,
                "review_rows": session.review_count,
                "data_type": session.data_type.name if session.data_type else "",
                "target_table": destination["target_table"] if destination else session.data_type.erp_target_table if session.data_type else "",
                "erp_form": erp_form,
                "section": destination.get("section", ERP_FORM_SECTION_BY_CODE.get(erp_form, "Autres")) if destination else ERP_FORM_SECTION_BY_CODE.get(erp_form, "Autres"),
                "mapping_count": mapping_count,
                "mapping_configured": bool(mapping_count and destination),
            })
        return Response({
            "files": files
        })

    def patch(self, request, department, session_id):
        role = get_user_role(request)
        if not request.user.is_superuser and role not in {"ADMIN", "OPERATOR", "VALIDATOR"}:
            return Response(
                {"detail": "Votre rôle ne permet pas de configurer la destination ERP du fichier."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if department not in {Department.MANGROVE.lower(), Department.REFORESTATION.lower()}:
            return Response({"detail": "Département invalide."}, status=status.HTTP_400_BAD_REQUEST)
        workspace_department = (
            Department.MANGROVE if department == Department.MANGROVE.lower()
            else Department.REFORESTATION
        )
        session = ImportSession.objects.filter(
            pk=session_id,
            department=workspace_department,
            excluded_from_erp=False,
        ).select_related("data_type", "import_job").first()
        if not session:
            return Response({"detail": "Fichier introuvable dans cet espace ERP."}, status=404)
        data_type_id = request.data.get("data_type_id")
        if not data_type_id:
            return Response({"detail": "Choisissez une destination ERP."}, status=400)
        target_type = DataType.objects.filter(
            pk=data_type_id,
            active=True,
            department="BLUE" if workspace_department == Department.MANGROVE else "GREEN",
        ).first()
        if not target_type:
            return Response({"detail": "Cette destination est inactive ou appartient à un autre espace."}, status=400)
        erp_form = erp_form_for_data_type(target_type)
        if not erp_form:
            return Response({"detail": "La destination sélectionnée n’est reliée à aucun formulaire ERP pris en charge."}, status=400)
        try:
            schema = get_erp_schema()
        except (ERPConfigurationError, ERPDeliveryError) as error:
            return Response({"detail": f"Impossible de vérifier la destination ERP : {error}"}, status=503)
        destination = _erp_destination_for_form(
            schema,
            erp_form,
            "BLUE" if workspace_department == Department.MANGROVE else "GREEN",
        )
        if not destination:
            return Response(
                {"detail": "La table liée à ce formulaire n’existe pas dans la base ERP connectée."},
                status=status.HTTP_409_CONFLICT,
            )
        if target_type.erp_target_table.casefold() != destination["target_table"].casefold():
            target_type.erp_target_table = destination["target_table"]
            target_type.save(update_fields=["erp_target_table"])
        if session.rows.filter(status=ImportRow.RowStatus.INTEGRATED).exists():
            return Response(
                {"detail": "Ce fichier contient déjà des lignes intégrées ; sa destination ne peut plus être modifiée."},
                status=status.HTTP_409_CONFLICT,
            )

        with transaction.atomic():
            session.data_type = target_type
            session.save(update_fields=["data_type"])
            if session.import_job_id:
                tab_ids = list(session.import_job.rows.values_list("source_tab_id", flat=True).distinct())
                if tab_ids:
                    SourceTab.objects.filter(pk__in=tab_ids).update(data_type=target_type)
            result = process_session(session)

        has_mapping = target_type.mappings.filter(active=True).exists()
        return Response({
            "detail": (
                f"Destination définie : {target_type.name} · {target_type.erp_target_table}. "
                f"{result['rows_processed']} ligne(s) recontrôlée(s)."
            ),
            "session_id": session.pk,
            "data_type_id": str(target_type.pk),
            "target_table": target_type.erp_target_table,
            "erp_form": erp_form_for_data_type(target_type),
            "section": destination.get("section", ERP_FORM_SECTION_BY_CODE.get(erp_form, "Autres")),
            "mapping_configured": has_mapping,
            **result,
        })

    def post(self, request, department, session_id):
        role = get_user_role(request)
        if not request.user.is_superuser and role not in {"ADMIN", "OPERATOR"}:
            return Response(
                {"detail": "Votre rôle ne permet pas de réintégrer un fichier dans la liste ERP."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if department not in {Department.MANGROVE.lower(), Department.REFORESTATION.lower()}:
            return Response({"detail": "Département invalide."}, status=status.HTTP_400_BAD_REQUEST)

        workspace_department = (
            Department.MANGROVE if department == Department.MANGROVE.lower()
            else Department.REFORESTATION
        )
        session = ImportSession.objects.filter(
            pk=session_id,
            department=workspace_department,
        ).first()
        if not session:
            return Response(
                {"detail": "Le fichier retiré est introuvable dans cet espace de travail."},
                status=status.HTTP_404_NOT_FOUND,
            )
        if not session.rows.exists():
            return Response(
                {"detail": "Ce fichier ne contient aucune ligne traitée et ne peut pas être ajouté à l’ERP."},
                status=status.HTTP_409_CONFLICT,
            )

        session.excluded_from_erp = False
        session.save(update_fields=["excluded_from_erp"])
        return Response({"detail": "Fichier ajouté à la liste de centralisation ERP."})

    def delete(self, request, department, session_id):
        role = get_user_role(request)
        if not request.user.is_superuser and role not in {"ADMIN", "OPERATOR"}:
            return Response(
                {"detail": "Votre rôle ne permet pas de retirer un fichier de la centralisation ERP."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if department not in {Department.MANGROVE.lower(), Department.REFORESTATION.lower()}:
            return Response({"detail": "Département invalide."}, status=status.HTTP_400_BAD_REQUEST)

        workspace_department = (
            Department.MANGROVE if department == Department.MANGROVE.lower()
            else Department.REFORESTATION
        )
        session = ImportSession.objects.filter(
            pk=session_id,
            department=workspace_department,
        ).first()
        if not session:
            return Response(
                {"detail": "Le fichier est introuvable dans cet espace de travail."},
                status=status.HTTP_404_NOT_FOUND,
            )
        if session.excluded_from_erp:
            return Response(
                {"detail": "Ce fichier est déjà retiré de la liste ERP."},
                status=status.HTTP_409_CONFLICT,
            )

        session.excluded_from_erp = True
        session.save(update_fields=["excluded_from_erp"])
        return Response({
            "detail": "Fichier retiré de la liste de centralisation ERP. Les données et l’historique sont conservés."
        })


class ERPIntegrationView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, department):
        role = get_user_role(request)
        if not request.user.is_superuser and role not in {"ADMIN", "OPERATOR"}:
            return Response(
                {"detail": "Votre rôle ne permet pas d’exporter les données vers l’ERP."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if department not in {Department.MANGROVE.lower(), Department.REFORESTATION.lower()}:
            return Response({"detail": "Département invalide."}, status=status.HTTP_400_BAD_REQUEST)

        workspace_department = (
            Department.MANGROVE if department == Department.MANGROVE.lower()
            else Department.REFORESTATION
        )
        session_id = request.query_params.get("session_id")
        session = None
        if session_id:
            session = ImportSession.objects.filter(
                pk=session_id,
                department=workspace_department,
                excluded_from_erp=False,
            ).first()
            if not session:
                return Response(
                    {"detail": "Le fichier demandé est introuvable dans cet espace."},
                    status=status.HTTP_404_NOT_FOUND,
                )
        validated_queryset = ImportRow.objects.filter(
            session__department=workspace_department,
            status=ImportRow.RowStatus.VALIDATED,
        )
        if session:
            validated_queryset = validated_queryset.filter(session=session)
        validated_rows = list(
            validated_queryset.select_related("session").order_by("session_id", "row_number")
        )
        if not validated_rows:
            return Response(
                {"detail": "Aucune ligne conforme n’est disponible pour cet espace."},
                status=status.HTTP_404_NOT_FOUND,
            )

        rows_by_session = defaultdict(list)
        for row in validated_rows:
            data = row.normalized_data or row.raw_data
            if data:
                rows_by_session[row.session_id].append((row, data))
        if not rows_by_session:
            return Response(
                {"detail": "Aucune ligne conforme ne contient de données exportables."},
                status=status.HTTP_404_NOT_FOUND,
            )

        workbook = Workbook()
        workbook.remove(workbook.active)
        used_sheet_names = set()
        for session_rows in rows_by_session.values():
            session = session_rows[0][0].session
            base_name = "".join(
                "_" if char in '[]:*?/\\' else char
                for char in session.file_name
            ).strip(" '")[:31] or f"Fichier_{session.pk}"
            sheet_name = base_name
            suffix = 2
            while sheet_name.casefold() in used_sheet_names:
                marker = f"_{suffix}"
                sheet_name = f"{base_name[:31 - len(marker)]}{marker}"
                suffix += 1
            used_sheet_names.add(sheet_name.casefold())

            sheet = workbook.create_sheet(sheet_name)
            data_rows = [data for _, data in session_rows]
            headers = list(dict.fromkeys(
                key for data in data_rows for key in data
            ))
            sheet.append(headers)
            for data in data_rows:
                values = [data.get(header) for header in headers]
                for index, value in enumerate(values):
                    if isinstance(value, (dict, list)):
                        value = json.dumps(value, ensure_ascii=False, default=str)
                    values[index] = value
                sheet.append(values)
                for cell in sheet[sheet.max_row]:
                    if isinstance(cell.value, str):
                        cell.data_type = "s"
            if headers:
                sheet.freeze_panes = "A2"
                sheet.auto_filter.ref = sheet.dimensions

        output = io.BytesIO()
        workbook.save(output)
        response = HttpResponse(
            output.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        filename = (
            f"etl-bondy-session-{session.pk}-lignes-conformes.xlsx"
            if session
            else f"etl-bondy-{department}-lignes-conformes.xlsx"
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    def post(self, request, department):
        role = get_user_role(request)
        if not request.user.is_superuser and role not in {"ADMIN", "OPERATOR"}:
            return Response({"detail": "Votre rôle ne permet pas l'intégration vers l'ERP."}, status=status.HTTP_403_FORBIDDEN)
        if department not in {Department.MANGROVE.lower(), Department.REFORESTATION.lower()}:
            return Response({"detail": "Département invalide."}, status=status.HTTP_400_BAD_REQUEST)
        workspace_department = (
            Department.MANGROVE if department == Department.MANGROVE.lower()
            else Department.REFORESTATION
        )
        started_at = timezone.now()
        try:
            validate_erp_configuration()
        except ERPConfigurationError as error:
            detail = f"Le connecteur REST de l'ERP n'est pas configuré : {error}"
            report = _create_processing_execution(
                user=request.user,
                department="BLUE" if workspace_department == Department.MANGROVE else "GREEN",
                started_at=started_at,
                source_files=[],
                result={
                    "execution_type": "ERP_INTEGRATION",
                    "outcome": "error",
                    "errors": 1,
                    "sessions_created": 0,
                    "rows_processed": 0,
                    "erp_status": "NOT_CONFIGURED",
                    "warnings": [detail],
                },
            )
            return Response(
                {"detail": detail, "execution_report": report},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        waiting_queryset = ImportSession.objects.filter(
                department=workspace_department,
                status__in=[SessionStatus.VALIDATED, SessionStatus.IN_REVIEW],
                excluded_from_erp=False,
            ).select_related("google_source", "data_type")
        requested_session_ids = request.data.get("session_ids")
        if requested_session_ids is not None:
            if (
                not isinstance(requested_session_ids, list)
                or not requested_session_ids
                or any(not str(value).isdigit() for value in requested_session_ids)
            ):
                return Response({"detail": "Sélectionnez au moins un fichier valide à centraliser."}, status=400)
            waiting_queryset = waiting_queryset.filter(pk__in=requested_session_ids)
        waiting_sessions = list(waiting_queryset)
        if requested_session_ids is not None and len(waiting_sessions) != len(set(map(int, requested_session_ids))):
            return Response({"detail": "Un fichier sélectionné est introuvable ou n’est plus prêt."}, status=404)
        unconfigured = [
            session for session in waiting_sessions
            if not session.data_type
            or not session.data_type.mappings.filter(active=True).exists()
            or not erp_form_for_data_type(session.data_type)
        ]
        if unconfigured:
            names = ", ".join(session.file_name for session in unconfigured[:5])
            return Response({
                "detail": f"Configurez la destination et les mappings avant la centralisation : {names}."
            }, status=status.HTTP_409_CONFLICT)
        source_files = [
            {"id": str(session.google_source_id or ""), "name": session.file_name}
            for session in waiting_sessions
        ]
        delivery = deliver_validated_rows(waiting_sessions)
        sent = delivery["sent"]
        errors = delivery["errors"]
        warnings = delivery["warnings"]

        outcome = "error" if errors and not sent else "success"
        detail = (
            f"{sent} ligne(s) transmise(s) à l'ERP."
            if not errors
            else f"{sent} ligne(s) transmise(s), {errors} en erreur."
        )
        report = _create_processing_execution(
            user=request.user,
            department="BLUE" if workspace_department == Department.MANGROVE else "GREEN",
            started_at=started_at,
            source_files=source_files,
            result={
                "execution_type": "ERP_INTEGRATION",
                "outcome": outcome,
                "errors": errors,
                "sessions_created": 0,
                "rows_processed": delivery["rows_processed"],
                "rows_sent": sent,
                "erp_status": "CONNECTED" if not errors else "PARTIAL",
                "warnings": warnings,
            },
            session_ids=[session.pk for session in waiting_sessions],
        )
        return Response(
            {"detail": detail, "sent": sent, "errors": errors, "execution_report": report},
            status=status.HTTP_502_BAD_GATEWAY if errors else status.HTTP_200_OK,
        )


class GoogleDriveSyncView(APIView):
    """Collecte uniquement les dossiers Drive explicitement autorisés."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from .domain_models import GoogleSourceType

        result = collect_configured_sources(request.user, GoogleSourceType.DRIVE_FOLDER)
        return _collection_response(result)


class GoogleSheetsSyncView(APIView):
    """Collecte uniquement les feuilles Sheets explicitement autorisées."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from .domain_models import GoogleSourceType

        result = collect_configured_sources(request.user, GoogleSourceType.GOOGLE_SHEET)
        return _collection_response(result)


class GoogleGmailSyncView(APIView):
    """Collecte uniquement les pièces jointes de recherches Gmail configurées."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from .domain_models import GoogleSourceType

        result = collect_configured_sources(request.user, GoogleSourceType.GMAIL_QUERY)
        return _collection_response(result)


class GoogleSourcesView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        account = get_google_account_for_user(request.user)
        from .domain_models import GoogleSource

        requested_department = request.query_params.get("department")
        if requested_department is not None and requested_department not in {"BLUE", "GREEN"}:
            return Response(
                {"detail": "Le département doit être BLUE ou GREEN."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        sources = GoogleSource.objects.none()
        if account:
            sources = GoogleSource.objects.filter(
                google_account=account,
                active=True,
            ).prefetch_related("tabs__data_type")
        try:
            erp_schema = get_erp_schema()
        except (ERPConfigurationError, ERPDeliveryError):
            erp_schema = None
        erp_destinations = _erp_destinations_from_schema(erp_schema)
        if erp_schema is not None:
            if requested_department in (None, "GREEN"):
                ensure_green_erp_data_types(erp_destinations)
            if requested_department in (None, "BLUE"):
                ensure_blue_erp_data_types(erp_destinations)
        configured_data_types = list(DataType.objects.filter(
            active=True,
            department__in=["BLUE", "GREEN"],
        ).exclude(code__startswith="AUTO_IMPORT_").prefetch_related("mappings", "rules").order_by("department", "integration_order"))
        if erp_schema is not None:
            destinations_by_form = {
                item["code"]: item for item in erp_destinations
                if item.get("actual_table_found")
            }
            configured_data_types = [
                data_type for data_type in configured_data_types
                if (destination := destinations_by_form.get(erp_form_for_data_type(data_type)))
                and data_type.department == destination["department"]
                and data_type.erp_target_table.casefold() == destination["target_table"].casefold()
            ]
        configured_departments = {data_type.department for data_type in configured_data_types}
        missing_departments = {"BLUE", "GREEN"} - configured_departments
        generic_types = ensure_generic_import_types() if missing_departments else {}
        available_data_types = [
            data_type
            for department in ("GREEN", "BLUE")
            for data_type in (
                [item for item in configured_data_types if item.department == department]
                or [generic_types[department]]
            )
        ]
        if requested_department:
            available_data_types = [
                data_type for data_type in available_data_types
                if data_type.department == requested_department
            ]
            if account:
                sources = sources.filter(department=requested_department)
        models_by_table = {
            str(model.get("table", "")).casefold(): model
            for model in (erp_schema or {}).get("models", [])
        }
        database_tables_by_name = {
            str(table.get("name", "")).casefold(): table
            for table in (erp_schema or {}).get("database", {}).get("tables", [])
        }

        def form_option(code, name, table, section):
            model = models_by_table.get(table.casefold())
            model_fields = model.get("fields", []) if model else []
            database_table = database_tables_by_name.get(table.casefold(), {})
            actual_columns = {
                str(column.get("name", "")).casefold()
                for column in database_table.get("columns", [])
            }
            return {
                "code": code,
                "name": name,
                "target_table": table,
                "section": section,
                "model": model.get("name", "") if model else "",
                "fields": [field["name"] for field in model_fields],
                "actual_table_found": bool(database_table),
                "schema_drift_fields": [
                    field["name"] for field in model_fields
                    if field.get("kind") != "object"
                    and str(field.get("column", "")).casefold() not in actual_columns
                ],
                "field_details": [
                    {
                        "name": field["name"],
                        "type": field["type"],
                        "kind": field["kind"],
                        "required": field["required"],
                        "list": field["list"],
                        "id": field["id"],
                        "has_default": field["has_default"],
                    }
                    for field in model_fields
                ],
                "relations": [
                    {"name": field["name"], **field["relation"]}
                    for field in model_fields
                    if field.get("relation")
                ],
            }

        erp_forms = [
            form_option(
                item["code"], item.get("name", item["code"]), item["target_table"],
                item.get("section", ERP_FORM_SECTION_BY_CODE.get(item["code"], "Autres")),
            )
            for item in erp_destinations
            if requested_department is None or item["department"] == requested_department
        ]

        def source_columns_for(data_type):
            return sorted({
                str(column)
                for row_data in ImportRow.objects.filter(
                    session__data_type=data_type,
                ).order_by("-updated_at").values_list("raw_data", flat=True)[:500]
                if isinstance(row_data, dict)
                for column in row_data
            })

        def mapping_warnings_for(data_type):
            source_columns = source_columns_for(data_type)
            source_names = {column.casefold() for column in source_columns}
            target_names = {
                str(field.get("name", "")).casefold()
                for field in models_by_table.get(data_type.erp_target_table.casefold(), {}).get("fields", [])
            }
            actual_table = database_tables_by_name.get(data_type.erp_target_table.casefold(), {})
            actual_column_names = {
                str(column.get("name", "")).casefold()
                for column in actual_table.get("columns", [])
            }
            model_fields = models_by_table.get(data_type.erp_target_table.casefold(), {}).get("fields", [])
            field_columns = {
                str(field.get("name", "")).casefold(): str(field.get("column", "")).casefold()
                for field in model_fields
                if field.get("kind") != "object"
            }
            target_fields_by_name = {
                str(field.get("name", "")).casefold(): field
                for field in models_by_table.get(data_type.erp_target_table.casefold(), {}).get("fields", [])
            }
            mappings = [mapping for mapping in data_type.mappings.all() if mapping.active]
            warnings = []
            if erp_schema is not None:
                if not actual_table:
                    warnings.append(f"La table ERP « {data_type.erp_target_table} » n'existe pas dans la base connectée.")
                warnings.extend(
                    f"Le champ cible « {mapping.target_field} » n'existe pas dans la table ERP « {data_type.erp_target_table} »."
                    for mapping in mappings
                    if mapping.target_field.casefold() not in target_names
                )
                warnings.extend(
                    f"La colonne physique ERP associée à « {mapping.target_field} » est absente de la table connectée."
                    for mapping in mappings
                    if mapping.target_field.casefold() in field_columns
                    and field_columns[mapping.target_field.casefold()] not in actual_column_names
                )
            if source_names:
                warnings.extend(
                    f"La colonne source « {mapping.source_column} » est absente des imports récents."
                    for mapping in mappings
                    if mapping.source_column.casefold() not in source_names
                )
            warnings.extend(
                f"Le type « {mapping.value_type} » ne correspond pas au type ERP « {target_field.get('type')} » pour « {mapping.target_field} »."
                for mapping in mappings
                if (target_field := target_fields_by_name.get(mapping.target_field.casefold()))
                and (compatible := _compatible_erp_mapping_types(target_field))
                and mapping.value_type not in compatible
            )
            return warnings

        return Response({
            "account_email": account.gmail_email if account else "",
            "has_refresh_token": bool(account and account.encrypted_refresh_token),
            "erp_schema": {
                "connected": erp_schema is not None,
                "models_count": len((erp_schema or {}).get("models", [])),
                "tables_count": len((erp_schema or {}).get("database", {}).get("tables", [])),
                "relations_count": len((erp_schema or {}).get("database", {}).get("relations", [])),
                "source": (erp_schema or {}).get("source", ""),
            },
            "sources": [
                {
                    "id": str(source.pk),
                    "name": source.source_name,
                    "type": source.get_source_type_display(),
                    "department": source.get_department_display(),
                    "tabs": [
                        tab.tab_name for tab in source.tabs.all()
                        if tab.active and tab.data_type.active
                    ],
                    "frequency_minutes": source.frequency_minutes,
                }
                for source in sources
            ],
            "data_types": [
                {
                    "id": str(data_type.pk),
                    "code": data_type.code,
                    "name": data_type.name,
                    "department": data_type.department,
                    "target_table": data_type.erp_target_table,
                    "erp_form": erp_form_for_data_type(data_type),
                    "section": ERP_FORM_SECTION_BY_CODE.get(erp_form_for_data_type(data_type), "Autres"),
                    "is_generic": is_generic_import_type(data_type),
                    "mappings": [
                        {
                            "source_column": mapping.source_column,
                            "target_field": mapping.target_field,
                            "value_type": mapping.value_type,
                            "required": mapping.required,
                            "transformation": mapping.transformation or "",
                        }
                        for mapping in data_type.mappings.all()
                        if mapping.active
                    ],
                    "source_columns": source_columns_for(data_type),
                    "mapping_warnings": mapping_warnings_for(data_type),
                    "rules": [
                        {
                            "field_name": rule.field_name,
                            "rule_type": rule.rule_type,
                            "parameters": rule.parameters or {},
                            "severity": rule.severity,
                        }
                        for rule in data_type.rules.all()
                        if rule.active
                    ],
                }
                for data_type in available_data_types
            ],
            "erp_forms": erp_forms,
        })

    def post(self, request):
        role = get_user_role(request)
        if not request.user.is_superuser and role not in {"ADMIN", "VALIDATOR"}:
            return Response({"detail": "Seuls les administrateurs et validateurs peuvent configurer les sources."}, status=403)

        account = get_google_account_for_user(request.user)
        if not account:
            return Response({"detail": "Liez d'abord le compte Google Workspace de cet utilisateur."}, status=400)

        source_type = request.data.get("source_type")
        file_id = str(request.data.get("google_file_id", "")).strip()
        source_name = str(request.data.get("source_name", "")).strip()
        tab_name = str(request.data.get("tab_name", "")).strip()
        try:
            data_type = DataType.objects.get(pk=request.data.get("data_type_id"), active=True)
            header_row = int(request.data.get("header_row", 1))
            frequency = int(request.data.get("frequency_minutes", 60))
        except (DataType.DoesNotExist, ValueError, TypeError):
            return Response({"detail": "Choisissez un type de données actif et des paramètres valides."}, status=400)

        if source_type not in GoogleSourceType.values:
            return Response({"detail": "Type de source Google invalide."}, status=400)
        if not file_id or len(file_id) > 255 or not source_name or len(source_name) > 255:
            return Response({"detail": "L'identifiant et le nom de la source sont obligatoires."}, status=400)
        if not tab_name or len(tab_name) > 255 or not 1 <= header_row <= 10000:
            return Response({"detail": "Indiquez un onglet et un numéro de ligne d'en-tête valides."}, status=400)
        if not 5 <= frequency <= 10080:
            return Response({"detail": "La fréquence doit être comprise entre 5 minutes et 7 jours."}, status=400)
        if data_type.department not in {"BLUE", "GREEN"}:
            return Response({"detail": "Le département du type de données n'est pas pris en charge."}, status=400)
        expected_department = data_type.department
        department = request.data.get("department", data_type.department)
        if department != expected_department:
            return Response({"detail": "Le département de la source doit correspondre au type de données."}, status=400)

        if source_type in {GoogleSourceType.DRIVE_FOLDER, GoogleSourceType.GOOGLE_SHEET}:
            metadata = get_drive_file(account, file_id)
            expected_mime = {
                GoogleSourceType.DRIVE_FOLDER: "application/vnd.google-apps.folder",
                GoogleSourceType.GOOGLE_SHEET: "application/vnd.google-apps.spreadsheet",
            }[source_type]
            owners = metadata.get("owners", []) if metadata else []
            owned_by_bondy = (
                any(
                    str(owner.get("emailAddress", "")).lower().endswith("@bondy.earth")
                    for owner in owners
                )
                if owners
                else bool(metadata and metadata.get("driveId"))
            )
            if not metadata or metadata.get("mimeType") != expected_mime or not owned_by_bondy:
                return Response(
                    {"detail": "La source doit être accessible par ce compte et appartenir au domaine Bondy ou à un Drive partagé de l'organisation."},
                    status=400,
                )
            if source_type == GoogleSourceType.GOOGLE_SHEET:
                check = read_sheet_values(account, file_id, f"'{tab_name.replace(chr(39), chr(39) * 2)}'!A{header_row}:A{header_row}")
                if check is None:
                    return Response({"detail": "Impossible de lire cet onglet avec le compte Google connecté."}, status=400)
            source_name = metadata.get("name", source_name)
        existing = GoogleSource.objects.filter(google_file_id=file_id).first()
        if existing and existing.google_account_id != account.pk:
            return Response({"detail": "Cette source est déjà liée à un autre compte Google."}, status=409)
        if existing and existing.source_type != source_type:
            return Response({"detail": "Cet identifiant Google est déjà enregistré sous un autre type de source."}, status=409)

        source, _ = GoogleSource.objects.update_or_create(
            google_file_id=file_id,
            defaults={
                "google_account": account,
                "source_type": source_type,
                "source_name": source_name,
                "department": department,
                "trigger_mode": SourceTriggerMode.SCHEDULED,
                "frequency_minutes": frequency,
                "active": True,
            },
        )
        SourceTab.objects.update_or_create(
            google_source=source,
            tab_name=tab_name,
            defaults={
                "data_type": data_type,
                "header_row": header_row,
                "active": True,
            },
        )
        return Response({"detail": "Source Google liée au compte connecté.", "source_id": str(source.pk)}, status=201)

    def delete(self, request):
        role = get_user_role(request)
        if not request.user.is_superuser and role not in {"ADMIN", "VALIDATOR"}:
            return Response({"detail": "Seuls les administrateurs et validateurs peuvent retirer une source."}, status=403)
        account = get_google_account_for_user(request.user)
        if not account:
            return Response({"detail": "Aucun compte Google Workspace actif n'est lié."}, status=400)
        source_id = request.data.get("source_id")
        source = GoogleSource.objects.filter(pk=source_id, google_account=account).first()
        if not source:
            return Response({"detail": "Source introuvable pour ce compte Google."}, status=404)
        source.active = False
        source.save(update_fields=["active"])
        return Response({"detail": "Source désactivée."})


class FieldMappingsView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        role = get_user_role(request)
        if not request.user.is_superuser and role not in {"ADMIN", "VALIDATOR"}:
            return Response({"detail": "Seuls les administrateurs et validateurs peuvent modifier les mappings."}, status=403)

        data_type_id = request.data.get("data_type_id")
        mappings = request.data.get("mappings")
        if not isinstance(mappings, list) or len(mappings) > 250:
            return Response({"detail": "La liste de mappings est invalide (250 lignes maximum)."}, status=400)
        data_type = DataType.objects.filter(pk=data_type_id, active=True).first()
        if not data_type:
            return Response({"detail": "Type de données actif introuvable."}, status=404)

        erp_form = str(request.data.get("erp_form", "")).strip()
        try:
            erp_schema = get_erp_schema()
        except (ERPConfigurationError, ERPDeliveryError) as error:
            return Response(
                {"detail": f"Impossible de vérifier le schéma ERP : {error}"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        destination = _erp_destination_for_form(erp_schema, erp_form, data_type.department)
        if not destination:
            label = "Green" if data_type.department == "GREEN" else "Mangrove"
            return Response(
                {"detail": f"Choisissez une destination {label} prise en charge et présente dans la base ERP connectée."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        data_type.erp_endpoint = erp_form
        data_type.erp_target_table = destination["target_table"]
        erp_model = next(
            (
                model for model in erp_schema["models"]
                if str(model.get("table", "")).casefold() == data_type.erp_target_table.casefold()
            ),
            None,
        )
        if not erp_model:
            return Response(
                {"detail": f"La table ERP « {data_type.erp_target_table} » n'existe pas dans le schéma connecté."},
                status=400,
            )
        erp_database_table = next(
            (
                table for table in erp_schema.get("database", {}).get("tables", [])
                if str(table.get("name", "")).casefold() == data_type.erp_target_table.casefold()
            ),
            None,
        )
        if not erp_database_table:
            return Response(
                {"detail": f"La table ERP « {data_type.erp_target_table} » est absente de la base connectée."},
                status=400,
            )
        actual_column_names = {
            str(column.get("name", "")).casefold()
            for column in erp_database_table.get("columns", [])
        }
        valid_target_fields = {
            str(field.get("name", "")).casefold(): field
            for field in erp_model.get("fields", [])
        }

        clean_mappings = []
        source_columns = set()
        target_fields = set()
        for index, mapping in enumerate(mappings):
            if not isinstance(mapping, dict):
                return Response({"detail": f"Mapping {index + 1} invalide."}, status=400)
            source = str(mapping.get("source_column", "")).strip()
            target = str(mapping.get("target_field", "")).strip()
            value_type = str(mapping.get("value_type", ValueType.TEXT)).strip()
            transformation = str(mapping.get("transformation", "")).strip()
            required = mapping.get("required", False)
            if (
                not source or len(source) > 255
                or not target or len(target) > 255
                or value_type not in ValueType.values
                or len(transformation) > 500
                or not isinstance(required, bool)
            ):
                return Response({"detail": f"Vérifiez les champs et le type du mapping {index + 1}."}, status=400)
            target_metadata = valid_target_fields.get(target.casefold())
            if not target_metadata:
                return Response(
                    {"detail": f"Le champ cible « {target} » n'existe pas dans la table ERP « {data_type.erp_target_table} » (mapping {index + 1})."},
                    status=400,
                )
            if target_metadata.get("id") and target_metadata.get("has_default"):
                return Response(
                    {"detail": f"Le champ « {target} » est un identifiant ERP généré automatiquement et ne doit pas être alimenté par le fichier."},
                    status=400,
                )
            physical_column = str(target_metadata.get("column", "")).casefold()
            if target_metadata.get("kind") != "object" and physical_column not in actual_column_names:
                return Response(
                    {"detail": f"Le champ ERP « {target} » n'a pas de colonne correspondante dans la base connectée."},
                    status=400,
                )
            compatible = _compatible_erp_mapping_types(target_metadata)
            if compatible and value_type not in compatible:
                return Response(
                    {"detail": f"Le mapping {index + 1} doit utiliser le type {', '.join(sorted(compatible))} pour le champ ERP « {target} » ({target_metadata.get('type')})."},
                    status=400,
                )
            if source.casefold() in source_columns or target.casefold() in target_fields:
                return Response({"detail": "Chaque colonne source et chaque champ cible ne peuvent apparaître qu’une fois."}, status=400)
            source_columns.add(source.casefold())
            target_fields.add(target.casefold())
            clean_mappings.append({
                "source_column": source,
                "target_field": target,
                "value_type": value_type,
                "required": required,
                "transformation": transformation or None,
            })

        with transaction.atomic():
            current = list(FieldMapping.objects.filter(data_type=data_type, active=True))
            version = max((item.version for item in current), default=0) + 1
            FieldMapping.objects.filter(data_type=data_type, active=True).update(active=False)
            FieldMapping.objects.bulk_create([
                FieldMapping(data_type=data_type, version=version, active=True, **mapping)
                for mapping in clean_mappings
            ])
            if data_type.department in {"GREEN", "BLUE"}:
                data_type.save(update_fields=["erp_endpoint", "erp_target_table"])

        return Response({
            "detail": "Mappings enregistrés. Ils seront utilisés lors des prochaines analyses.",
            "mappings": clean_mappings,
            "erp_form": erp_form_for_data_type(data_type),
            "target_table": data_type.erp_target_table,
            "section": destination.get("section", ERP_FORM_SECTION_BY_CODE.get(erp_form_for_data_type(data_type), "Autres")),
        })


class AIProviderConfigurationView(APIView):
    permission_classes = [IsAuthenticated]
    PROVIDERS = {"gemini", "openai", "anthropic", "azure_openai", "openai_compatible"}

    @staticmethod
    def _can_manage(request):
        return request.user.is_superuser or get_user_role(request) == "ADMIN"

    @classmethod
    def _status(cls):
        configurations = list(AIProviderConfiguration.objects.filter(encrypted_api_key__gt="").order_by("provider"))
        active = next((item for item in configurations if item.active), None)
        if not active:
            gemini_env = os.environ.get("GEMINI_API_KEY", "").strip()
            if gemini_env:
                active = None
                environment_provider = "gemini"
            else:
                environment_provider = ""
        else:
            environment_provider = ""
        return {
            "provider": active.provider if active else environment_provider,
            "configured": bool(active) or bool(environment_provider),
            "key_saved": bool(active),
            "source": "configuration" if active else "environment" if environment_provider else "none",
            "model": active.model if active else os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip(),
            "base_url": active.base_url if active else "",
            "providers": [
                {
                    "provider": item.provider,
                    "active": item.active,
                    "model": item.model,
                    "base_url": item.base_url,
                }
                for item in configurations
            ],
        }

    def get(self, request):
        if not self._can_manage(request):
            return Response({"detail": "Seuls les administrateurs peuvent gérer les clés API."}, status=403)
        return Response(self._status())

    def post(self, request):
        if not self._can_manage(request):
            return Response({"detail": "Seuls les administrateurs peuvent gérer les clés API."}, status=403)
        provider = str(request.data.get("provider", "gemini")).strip()
        api_key = request.data.get("api_key")
        model = str(request.data.get("model", "")).strip()
        base_url = str(request.data.get("base_url", "")).strip()
        if provider not in self.PROVIDERS:
            return Response({"detail": "Fournisseur IA non pris en charge."}, status=400)
        if not isinstance(api_key, str) or not api_key.strip() or len(api_key.strip()) > 2000:
            return Response(
                {"detail": "Saisissez une clé API valide (2000 caractères maximum)."},
                status=400,
            )
        if len(model) > 255 or len(base_url) > 1000:
            return Response({"detail": "Le modèle ou l'adresse de service est trop long."}, status=400)
        AIProviderConfiguration.objects.update(active=False)
        AIProviderConfiguration.objects.update_or_create(
            provider=provider,
            defaults={
                "encrypted_api_key": encrypt_google_token(api_key.strip()),
                "model": model,
                "base_url": base_url,
                "active": True,
            },
        )
        return Response({"detail": f"Clé API {provider} enregistrée de manière chiffrée.", **self._status()})

    def delete(self, request):
        if not self._can_manage(request):
            return Response({"detail": "Seuls les administrateurs peuvent gérer les clés API."}, status=403)
        provider = str(request.data.get("provider", "gemini")).strip()
        configuration = AIProviderConfiguration.objects.filter(provider=provider).first()
        if not configuration:
            return Response({"detail": "Aucune clé enregistrée pour ce fournisseur."}, status=404)
        configuration.delete()
        if provider == "gemini":
            return Response({"detail": "Clé Gemini enregistrée supprimée.", **self._status()})
        return Response({"detail": f"Clé {provider} enregistrée supprimée.", **self._status()})


class GoogleDiscoveriesView(APIView):
    permission_classes = [RolePermission]

    def get(self, request):
        account = get_google_account_for_user(request.user)
        if not account:
            return Response(
                {"detail": "Aucun compte Google Workspace Bondy actif n'est lié à cet utilisateur."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        discovery = discover_google_files(account)
        files = discovery["files"]
        source_keys = {
            source.google_file_id
            for source in GoogleSource.objects.filter(google_account=account, active=True)
        }
        for item in files:
            item_key = (
                f"{item['kind']}:gmail-attachment:{item['id']}"
                if item["kind"] == GoogleSourceType.GMAIL_ATTACHMENT
                else f"{item['kind']}:{item['id']}"
            )
            item["imported"] = item_key in source_keys
        return Response({"files": files, "warnings": discovery["warnings"]})

    def post(self, request):
        account = get_google_account_for_user(request.user)
        if not account:
            return Response(
                {"detail": "Aucun compte Google Workspace Bondy actif n'est lié à cet utilisateur."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        item_id = str(request.data.get("file_id", "")).strip()
        item_kind = request.data.get("kind")
        try:
            data_type = DataType.objects.get(pk=request.data.get("data_type_id"), active=True)
            header_row = int(request.data.get("header_row", 1))
        except (DataType.DoesNotExist, ValueError, TypeError):
            return Response({"detail": "Choisissez un type de données actif."}, status=status.HTTP_400_BAD_REQUEST)
        if not item_id or len(item_id) > 200:
            return Response({"detail": "Le fichier sélectionné est invalide."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            result = import_discovered_file(
                request.user, account, item_id, item_kind, data_type, header_row
            )
            session_ids = result.get("session_ids") or (
                [result["session_id"]] if result.get("session_id") else []
            )
            processing_results = []
            for session_id in session_ids:
                session = ImportSession.objects.select_related("data_type").get(pk=session_id)
                processing_results.append(process_session(session))
            result["processing"] = {
                "rows_processed": sum(item["rows_processed"] for item in processing_results),
                "rows_in_error": sum(item["rows_in_error"] for item in processing_results),
                "rows_for_review": sum(item["rows_for_review"] for item in processing_results),
            }
        except ValueError as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)


class GoogleDriveFoldersView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        account = get_google_account_for_user(request.user)
        if not account:
            return Response(
                {"detail": "Aucun compte Google Workspace Bondy actif n'est lié à cet utilisateur."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(discover_drive_folders(account))


class GoogleAutoSyncView(APIView):
    permission_classes = [RolePermission]

    def post(self, request):
        department = request.data.get("department")
        if department is not None and department not in {"BLUE", "GREEN"}:
            return Response(
                {"detail": "Le département de traitement doit être BLUE ou GREEN."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        selected_files = request.data.get("selected_files")
        if (
            not isinstance(selected_files, list)
            or not selected_files
            or len(selected_files) > 1000
            or any(
                not isinstance(item, dict)
                or not isinstance(item.get("id"), str)
                or not item["id"].strip()
                or len(item["id"]) > 255
                or item.get("kind") not in {
                    GoogleSourceType.DRIVE_FILE,
                    GoogleSourceType.GOOGLE_SHEET,
                    GoogleSourceType.GMAIL_ATTACHMENT,
                }
                for item in selected_files
            )
        ):
            return Response(
                {"detail": "Sélectionnez au moins un fichier valide à analyser."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        selected_file_types = request.data.get("selected_file_types", [])
        if (
            not isinstance(selected_file_types, list)
            or len(selected_file_types) > 1000
            or any(
                not isinstance(item, dict)
                or not isinstance(item.get("id"), str)
                or not item["id"].strip()
                or len(item["id"]) > 255
                or item.get("kind") not in {
                    GoogleSourceType.DRIVE_FILE,
                    GoogleSourceType.GOOGLE_SHEET,
                    GoogleSourceType.GMAIL_ATTACHMENT,
                }
                or not isinstance(item.get("data_type_id"), str)
                or not item["data_type_id"].strip()
                for item in selected_file_types
            )
        ):
            return Response(
                {"detail": "Les types de données sélectionnés sont invalides."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        collection_options = {
            "selected_files": selected_files,
            "selected_file_types": selected_file_types,
        }
        if department is not None:
            collection_options["expected_department"] = department
        started_at = timezone.now()
        result = auto_collect_and_process(request.user, **collection_options)
        report = _create_processing_execution(
            user=request.user,
            department=department or "GREEN",
            started_at=started_at,
            source_files=selected_files,
            result=result,
            session_ids=result.get("session_ids", []),
        )
        result["execution_report"] = report
        return Response(result)


class ProcessingRunView(APIView):
    """Applique les mappings et les règles configurés à une session collectée."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        role = get_user_role(request)
        if not request.user.is_superuser and role not in {"ADMIN", "VALIDATOR", "OPERATOR"}:
            return Response({"detail": "Votre rôle ne permet pas de lancer un traitement."}, status=status.HTTP_403_FORBIDDEN)

        session_id = request.data.get("session_id")
        if not session_id:
            return Response({"detail": "Choisissez une session collectée à traiter."}, status=400)
        try:
            session = ImportSession.objects.select_related("data_type").get(pk=session_id)
        except (ImportSession.DoesNotExist, ValueError, TypeError):
            return Response({"detail": "La session demandée est introuvable."}, status=404)
        if not session.google_source_id:
            return Response(
                {"detail": "Seules les sessions provenant d'une source Google configurée peuvent être traitées."},
                status=400,
            )
        expected_department = request.data.get("department")
        if expected_department is not None:
            department_sessions = {
                "BLUE": Department.MANGROVE,
                "GREEN": Department.REFORESTATION,
            }
            if expected_department not in department_sessions:
                return Response(
                    {"detail": "Le département de traitement doit être BLUE ou GREEN."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if session.department != department_sessions[expected_department]:
                return Response(
                    {"detail": "Cette session appartient à un autre département de travail."},
                    status=status.HTTP_409_CONFLICT,
                )
        started_at = timezone.now()
        try:
            refreshed_session_ids = []
            source_sessions = []
            sheets_scanned = 0
            rows_scanned = 0
            if session.google_source.source_type == GoogleSourceType.GOOGLE_SHEET:
                account = get_google_account_for_user(request.user)
                if not account:
                    raise ValueError("Le compte Google lié est indisponible ; la feuille n'a pas été relue.")
                source_row = (
                    session.import_job.rows.select_related("source_tab")
                    .order_by("row_number").first()
                    if session.import_job_id else None
                )
                refreshed = import_discovered_file(
                    request.user,
                    account,
                    session.google_source.google_file_id,
                    GoogleSourceType.GOOGLE_SHEET,
                    session.data_type,
                    header_row=source_row.source_tab.header_row if source_row else 1,
                    use_ai=False,
                )
                refreshed_session_ids = refreshed.get("session_ids", [])
                sheets_scanned = refreshed.get("sheets_scanned", 0)
                rows_scanned = refreshed.get("rows_scanned", 0)

                # Reprocess the newest imported version of every configured sheet tab,
                # even when the current file has no content changes.
                candidates = (
                    ImportSession.objects.filter(
                        google_source=session.google_source,
                        import_job__rows__source_tab__active=True,
                    )
                    .distinct()
                    .order_by("-created_at", "-pk")
                )
                latest_by_tab = {}
                for candidate in candidates:
                    tab_ids = candidate.import_job.rows.values_list(
                        "source_tab_id", flat=True
                    ).distinct()
                    for tab_id in tab_ids:
                        latest_by_tab.setdefault(tab_id, candidate)
                source_sessions = list({item.pk: item for item in latest_by_tab.values()}.values())
                if not source_sessions:
                    fallback_ids = refreshed_session_ids or [session.pk]
                    source_sessions = list(
                        ImportSession.objects.filter(pk__in=fallback_ids)
                        .select_related("data_type")
                        .order_by("created_at", "pk")
                    )

                if source_sessions:
                    processed = [process_session(item) for item in source_sessions]
                    result = {
                        "session_id": session.pk,
                        "rows_processed": sum(item["rows_processed"] for item in processed),
                        "rows_valid": sum(item["rows_valid"] for item in processed),
                        "rows_in_error": sum(item["rows_in_error"] for item in processed),
                        "rows_for_review": sum(item["rows_for_review"] for item in processed),
                        "rows_flagged": sum(item["rows_flagged"] for item in processed),
                        "mappings_applied": sum(item["mappings_applied"] for item in processed),
                        "rules_applied": sum(item["rules_applied"] for item in processed),
                        "sessions_created": len(refreshed_session_ids),
                        "session_ids": [item.pk for item in source_sessions],
                        "sheets_scanned": sheets_scanned,
                        "rows_scanned": rows_scanned,
                        "source_refreshed": True,
                        "mode": "RELECTURE_TOUTES_LES_FEUILLES_ET_REGLES",
                    }
                else:
                    result = process_session(session)
                    result["source_refreshed"] = True
                    result["sessions_created"] = 0
                    result["session_ids"] = [session.pk]
                    result["sheets_scanned"] = sheets_scanned
                    result["rows_scanned"] = rows_scanned
            else:
                result = process_session(session)
                result["source_refreshed"] = False
                result["sessions_created"] = 0
                result["session_ids"] = [session.pk]
        except ValueError as error:
            return Response({"detail": str(error)}, status=400)
        report = _create_processing_execution(
            user=request.user,
            department="BLUE" if session.department == Department.MANGROVE else "GREEN",
            started_at=started_at,
            source_files=[{"id": str(session.google_source.google_file_id), "name": session.file_name}]
            if session.google_source_id else [],
            result={
                **result,
                "execution_type": "SESSION_REPROCESSING",
                "sessions_created": 0,
                "files_scanned": 0,
                "outcome": "imported",
                "warnings": [],
            },
            session_ids=result.get("session_ids", [session.pk]),
        )
        result["execution_report"] = report
        return Response(result)


class ProcessingHistoryView(APIView):
    """Historique des traitements récents."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            limit = max(1, min(int(request.GET.get("limit", 20)), 100))
        except ValueError:
            return Response({"detail": "Le paramètre limit doit être un nombre."}, status=400)
        department = request.query_params.get("department")
        department_sessions = {
            "BLUE": Department.MANGROVE,
            "GREEN": Department.REFORESTATION,
        }
        if department is not None and department not in department_sessions:
            return Response(
                {"detail": "Le département de traitement doit être BLUE ou GREEN."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        sessions = ImportSession.objects.select_related("created_by", "google_source")
        if department:
            sessions = sessions.filter(department=department_sessions[department])
        sessions = list(sessions.order_by("-created_at")[:limit])
        history = ImportSessionSerializer(sessions, many=True).data
        return Response({
            "history": [
                {
                    **session_data,
                    "created_by": session.created_by.email if session.created_by else None,
                }
                for session, session_data in zip(sessions, history)
            ]
        })


class ProcessingExecutionReportsView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, execution_id=None):
        if execution_id is None:
            return Response(
                {"detail": "Un rapport d’exécution est requis."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        report = ProcessingExecution.objects.filter(pk=execution_id).first()
        if not report:
            return Response({"detail": "Le rapport demandé est introuvable."}, status=status.HTTP_404_NOT_FOUND)
        if report.department != Department.REFORESTATION:
            return Response(
                {"detail": "Le retrait d’un fichier à vérifier est disponible uniquement pour l’espace GREEN."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        session_id = request.data.get("session_id")
        if session_id is None:
            return Response({"detail": "Le champ session_id est obligatoire."}, status=status.HTTP_400_BAD_REQUEST)

        details = list(report.details)
        target = next(
            (item for item in details if str(item.get("session_id")) == str(session_id)),
            None,
        )
        if target is None:
            return Response(
                {"detail": "Ce fichier ne fait pas partie du rapport demandé."},
                status=status.HTTP_404_NOT_FOUND,
            )
        if not target.get("error_rows") and not target.get("review_rows"):
            return Response(
                {"detail": "Ce fichier ne nécessite aucune vérification."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        target["review_dismissed"] = True
        report.details = details
        report.save(update_fields=["details"])
        return Response({
            "detail": "Fichier retiré de la liste à vérifier. L’historique et les données importées sont conservés.",
            "session_id": session_id,
        })

    def get(self, request, execution_id=None):
        department = request.query_params.get("department")
        department_sessions = {
            "BLUE": Department.MANGROVE,
            "GREEN": Department.REFORESTATION,
        }
        reports = ProcessingExecution.objects.all()
        if department:
            if department not in department_sessions:
                return Response(
                    {"detail": "Le département de traitement doit être BLUE ou GREEN."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            reports = reports.filter(department=department_sessions[department])
        if execution_id is None:
            try:
                limit = max(1, min(int(request.query_params.get("limit", 20)), 100))
            except ValueError:
                return Response({"detail": "Le paramètre limit doit être un nombre."}, status=400)
            return Response({
                "reports": [
                    {
                        "id": str(report.pk),
                        "department": "BLUE" if report.department == Department.MANGROVE else "GREEN",
                        "status": report.status,
                        "started_at": report.started_at,
                        "completed_at": report.completed_at,
                        "summary": report.summary,
                        "source_files": report.source_files,
                        "warnings": report.warnings,
                    }
                    for report in reports[:limit]
                ]
            })

        report = reports.filter(pk=execution_id).first()
        if not report:
            return Response({"detail": "Le rapport demandé est introuvable."}, status=404)
        payload = {
            "id": str(report.pk),
            "department": "BLUE" if report.department == Department.MANGROVE else "GREEN",
            "status": report.status,
            "started_at": report.started_at,
            "completed_at": report.completed_at,
            "summary": report.summary,
            "source_files": report.source_files,
            "details": report.details,
            "warnings": report.warnings,
        }
        export_format = request.query_params.get("export")
        if export_format not in {"csv", "anomalies"}:
            return Response(payload)

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "record_type", "execution_id", "department", "execution_status",
            "started_at", "completed_at", "metric", "value", "file_name",
            "session_id", "row_number", "row_status", "columns", "message",
            "raw_data", "normalized_data", "erp_references", "warnings",
        ])
        if export_format == "csv":
            writer.writerow([
                "summary", str(report.pk), payload["department"], report.status,
                report.started_at.isoformat(), report.completed_at.isoformat(),
                "counters", json.dumps(report.summary, ensure_ascii=False),
                "", "", "", "", "", "", "", "", "",
                json.dumps(report.warnings, ensure_ascii=False),
            ])
        for detail in report.details:
            anomalies = detail.get("anomalies", [])
            if export_format == "anomalies" and not anomalies:
                continue
            if export_format == "csv":
                writer.writerow([
                    "file", str(report.pk), payload["department"], report.status,
                    report.started_at.isoformat(), report.completed_at.isoformat(),
                    "session", json.dumps({
                        key: value for key, value in detail.items() if key != "anomalies"
                    }, ensure_ascii=False),
                    detail.get("file_name", ""), detail.get("session_id", ""),
                    "", detail.get("status", ""), "", "", "", "",
                    "; ".join(detail.get("erp_references", [])), "",
                ])
            for anomaly in anomalies:
                writer.writerow([
                    "anomaly",
                    str(report.pk),
                    payload["department"],
                    report.status,
                    report.started_at.isoformat(),
                    report.completed_at.isoformat(),
                    "row",
                    "",
                    detail.get("file_name", ""),
                    detail.get("session_id", ""),
                    anomaly.get("row_number", ""),
                    anomaly.get("status", ""),
                    "; ".join(anomaly.get("columns", [])),
                    anomaly.get("message", ""),
                    json.dumps(anomaly.get("raw_data", {}), ensure_ascii=False),
                    json.dumps(anomaly.get("normalized_data", {}), ensure_ascii=False),
                    "; ".join(anomaly.get("erp_references", [])),
                    "",
                ])
        response = HttpResponse(output.getvalue(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = (
            f'attachment; filename="etl-bondy-{"anomalies" if export_format == "anomalies" else "report"}-{report.pk}.csv"'
        )
        return response
