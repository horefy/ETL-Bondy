from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from imports_app.domain_models import GoogleAccount, GoogleAccountStatus
from imports_app.erp_service import (
    ERPConfigurationError,
    deliver_validated_rows,
    validate_erp_configuration,
)
from imports_app.ingestion import collect_configured_sources, process_session
from imports_app.models import ImportRow, ImportSession


class Command(BaseCommand):
    help = "Collecte les sources Google configurées, applique les mappings et envoie les lignes valides à l'ERP."

    def handle(self, *args, **options):
        user_model = get_user_model()
        totals = {
            "sources_checked": 0,
            "sessions_created": 0,
            "rows_processed": 0,
            "rows_sent": 0,
            "rows_with_errors": 0,
            "errors": 0,
        }
        accounts = GoogleAccount.objects.filter(
            status=GoogleAccountStatus.ACTIVE,
            gmail_email__iendswith="@bondy.earth",
        )
        if not accounts.exists():
            raise CommandError("Aucun compte Google Workspace Bondy actif n'est configuré.")
        for account in accounts.iterator():
            user = user_model.objects.filter(
                email__iexact=account.gmail_email,
                is_active=True,
            ).first()
            if not user:
                totals["errors"] += 1
                self.stderr.write(
                    f"Aucun utilisateur actif pour le compte Google {account.gmail_email}."
                )
                continue

            collection = collect_configured_sources(user, only_due=True)
            totals["sources_checked"] += collection["sources_checked"]
            totals["sessions_created"] += collection["sessions_created"]
            totals["errors"] += collection["errors"]
            self.stdout.write(f"{account.gmail_email}: {collection['detail']}")
            if collection["outcome"] == "not_configured":
                totals["errors"] += 1
                self.stderr.write(
                    f"{account.gmail_email}: aucune source Google active avec onglet et type configurés."
                )

            configured_sessions = ImportSession.objects.filter(
                google_source__google_account=account,
                google_source__active=True,
                google_source__tabs__active=True,
                google_source__tabs__data_type__active=True,
                data_type__active=True,
                excluded_from_erp=False,
            ).distinct()
            pending_sessions = configured_sessions.filter(
                rows__status=ImportRow.RowStatus.PENDING,
            ).select_related("data_type")
            for session in pending_sessions:
                try:
                    result = process_session(session)
                except ValueError as error:
                    totals["errors"] += 1
                    self.stderr.write(f"{session.file_name}: traitement impossible : {error}")
                    continue
                totals["rows_processed"] += result["rows_processed"]
                totals["rows_with_errors"] += (
                    result["rows_in_error"] + result["rows_for_review"]
                )

            delivery_sessions = list(
                configured_sessions.filter(
                    rows__status=ImportRow.RowStatus.VALIDATED,
                ).select_related("data_type")
            )
            if not delivery_sessions:
                continue
            try:
                validate_erp_configuration()
            except ERPConfigurationError as error:
                totals["errors"] += 1
                self.stderr.write(
                    f"{account.gmail_email}: envoi ERP impossible : {error}"
                )
                continue

            delivery = deliver_validated_rows(delivery_sessions)
            totals["rows_sent"] += delivery["sent"]
            totals["errors"] += delivery["errors"]
            for warning in delivery["warnings"]:
                self.stderr.write(f"{account.gmail_email}: {warning}")

        message = (
            "Synchronisation automatique terminée : "
            f"{totals['sources_checked']} source(s) consultée(s), "
            f"{totals['sessions_created']} import(s), "
            f"{totals['rows_processed']} ligne(s) contrôlée(s), "
            f"{totals['rows_with_errors']} anomalie(s) laissée(s) à vérifier, "
            f"{totals['rows_sent']} ligne(s) envoyée(s) à l’ERP, "
            f"{totals['errors']} erreur(s)."
        )
        if totals["errors"]:
            self.stderr.write(self.style.ERROR(message))
            raise CommandError("La synchronisation automatique est incomplète.")
        self.stdout.write(self.style.SUCCESS(message))
