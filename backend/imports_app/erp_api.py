import hmac

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.db import transaction
from django.db.models import Q
from rest_framework import status
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import APIException, AuthenticationFailed
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Department, ImportRow, IntegrationLog
from .erp_service import check_erp_connection, make_idempotency_key
from .ingestion import BLUE_ERP_FORM_TABLES, GREEN_ERP_FORM_TABLES


class ERPQueueNotConfigured(APIException):
    status_code = 503
    default_detail = "ERP_PULL_API_TOKEN n'est pas configuré côté ETL."
    default_code = "erp_queue_not_configured"


class ERPServicePrincipal(AnonymousUser):
    @property
    def is_authenticated(self):
        return True


class ERPApiTokenAuthentication(BaseAuthentication):
    def authenticate(self, request):
        expected_token = getattr(settings, "ERP_PULL_API_TOKEN", "").strip()
        if not expected_token:
            raise ERPQueueNotConfigured()

        authorization = request.headers.get("Authorization", "")
        scheme, separator, supplied_token = authorization.partition(" ")
        if (
            not separator
            or scheme.lower() != "bearer"
            or not supplied_token
            or not hmac.compare_digest(supplied_token, expected_token)
        ):
            raise AuthenticationFailed("Jeton ERP absent ou invalide.")
        return ERPServicePrincipal(), supplied_token

    def authenticate_header(self, request):
        return "Bearer"


class ERPQueueBaseView(APIView):
    authentication_classes = [ERPApiTokenAuthentication]
    permission_classes = [IsAuthenticated]

    department_by_route = {
        Department.MANGROVE.lower(): "BLUE",
        Department.REFORESTATION.lower(): "GREEN",
    }


class ERPConnectionStatusView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(check_erp_connection())


class ERPQueueView(ERPQueueBaseView):
    def get(self, request, department):
        workspace_department = self.department_by_route.get(department)
        if workspace_department is None:
            return Response({"detail": "Département invalide."}, status=status.HTTP_400_BAD_REQUEST)
        supported_forms = GREEN_ERP_FORM_TABLES if workspace_department == "GREEN" else BLUE_ERP_FORM_TABLES

        row = (
            ImportRow.objects.filter(
                session__department=(
                    Department.MANGROVE
                    if workspace_department == "BLUE"
                    else Department.REFORESTATION
                ),
                session__excluded_from_erp=False,
                session__data_type__department=workspace_department,
                session__data_type__active=True,
                session__data_type__mappings__active=True,
                status=ImportRow.RowStatus.VALIDATED,
            )
            .filter(
                Q(session__data_type__erp_endpoint__in=supported_forms)
                | Q(session__data_type__code__in=supported_forms)
            )
            .exclude(session__data_type__erp_target_table="")
            .distinct()
            .select_related("session", "session__data_type")
            .order_by(
                "session__data_type__integration_order",
                "session__created_at",
                "session_id",
                "row_number",
            )
            .first()
        )
        if row is None:
            return Response({
                "available": False,
                "department": workspace_department,
                "detail": "Aucune ligne validée n'est en attente pour cet espace.",
            })

        session = row.session
        data_type = session.data_type
        return Response({
            "available": True,
            "row_id": row.pk,
            "department": workspace_department,
            "target_table": data_type.erp_target_table,
            "data_type": data_type.code,
            "idempotency_key": make_idempotency_key(session, row),
            "source": {
                "session_id": session.pk,
                "file_name": session.file_name,
                "row_number": row.row_number,
            },
            "data": row.normalized_data or row.raw_data,
        })


class ERPQueueAcknowledgeView(ERPQueueBaseView):
    def post(self, request, department):
        workspace_department = self.department_by_route.get(department)
        if workspace_department is None:
            return Response({"detail": "Département invalide."}, status=status.HTTP_400_BAD_REQUEST)

        row_id = request.data.get("row_id")
        if row_id in (None, ""):
            return Response(
                {"detail": "Le champ row_id est obligatoire."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not str(row_id).isdigit() or int(row_id) < 1:
            return Response(
                {"detail": "Le champ row_id doit être un identifiant numérique positif."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        row_id = int(row_id)
        supplied_erp_id = request.data.get("erp_id")
        erp_id = str(supplied_erp_id).strip()[:120] if supplied_erp_id else ""
        session_department = (
            Department.MANGROVE
            if workspace_department == "BLUE"
            else Department.REFORESTATION
        )
        supported_forms = GREEN_ERP_FORM_TABLES if workspace_department == "GREEN" else BLUE_ERP_FORM_TABLES

        with transaction.atomic():
            row = (
                ImportRow.objects.select_for_update()
                .filter(
                    pk=row_id,
                    session__department=session_department,
                    session__excluded_from_erp=False,
                    session__data_type__department=workspace_department,
                    session__data_type__active=True,
                    session__data_type__mappings__active=True,
                )
                .filter(
                    Q(session__data_type__erp_endpoint__in=supported_forms)
                    | Q(session__data_type__code__in=supported_forms)
                )
                .exclude(session__data_type__erp_target_table="")
                .select_related("session", "session__data_type")
                .first()
            )
            if row is None:
                return Response(
                    {"detail": "Ligne introuvable dans cet espace de travail."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            if row.status == ImportRow.RowStatus.INTEGRATED:
                existing_log = row.integration_logs.filter(
                    status=IntegrationLog.LogStatus.OK
                ).first()
                if existing_log:
                    return Response({
                        "detail": "Cette ligne a déjà été confirmée.",
                        "row_id": row.pk,
                        "erp_id": existing_log.erp_id,
                        "already_confirmed": True,
                    })
                return Response(
                    {"detail": "Cette ligne est déjà intégrée."},
                    status=status.HTTP_409_CONFLICT,
                )
            if row.status != ImportRow.RowStatus.VALIDATED:
                return Response(
                    {"detail": "Seules les lignes validées peuvent être confirmées."},
                    status=status.HTTP_409_CONFLICT,
                )

            data_type = row.session.data_type
            row.status = ImportRow.RowStatus.INTEGRATED
            row.save(update_fields=["status", "updated_at"])
            IntegrationLog.objects.create(
                session=row.session,
                row=row,
                department=row.session.department,
                target_table=data_type.erp_target_table,
                status=IntegrationLog.LogStatus.OK,
                erp_id=erp_id,
                message="Ligne récupérée et confirmée par l'ERP.",
            )

        return Response({
            "detail": "Insertion ERP confirmée.",
            "row_id": row.pk,
            "erp_id": erp_id,
            "already_confirmed": False,
        })
