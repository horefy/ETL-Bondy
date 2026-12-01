import csv
import hashlib
import io
import json
import logging
import os
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.utils import parseaddr
from types import SimpleNamespace

from django.db import transaction
from django.utils import timezone
import xlrd
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl import load_workbook

from .domain_models import (
    Control,
    ControlSeverity,
    GoogleSourceType,
    ImportJob,
    ImportStatus,
    ImportedRow,
    ImportedRowStatus,
    NormalizedData,
    NormalizedDataStatus,
    PortalUser,
    Processing,
    ProcessingMode,
    ProcessingStatus,
    RuleSeverity,
    RuleType,
    SourceTab,
    SyncStatus,
    SyncTrigger,
    Synchronization,
    Validation,
    ValidationStatus,
)
from .models import Department, ImportRow, ImportSession, SessionStatus
from .ai_service import (
    AIConfigurationError,
    AIServiceError,
    classify_spreadsheet,
    clean_spreadsheet_rows,
    get_gemini_api_key,
    require_gemini_configuration,
)
from .google_service import (
    download_drive_file,
    get_drive_file,
    get_gmail_attachment,
    get_gmail_message,
    get_spreadsheet_metadata,
    list_drive_files,
    list_gmail_messages,
    read_sheet_values,
)

logger = logging.getLogger(__name__)

GOOGLE_SHEET_MIME = "application/vnd.google-apps.spreadsheet"
EXCEL_MIMES = {
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel",
    "application/vnd.ms-excel.sheet.macroEnabled.12",
    "text/csv",
}
SPREADSHEET_EXTENSIONS = {".xlsx", ".xlsm", ".xls", ".csv"}
MAX_FILE_BYTES = 15 * 1024 * 1024
GOOGLE_SHEET_PAGE_ROWS = 10002
AI_CLEAN_BATCH_SIZE = 20
GENERIC_IMPORT_PREFIX = "AUTO_IMPORT_"
GENERIC_IMPORT_DEPARTMENTS = (
    ("GREEN", "Import générique - Green (à classer)"),
    ("BLUE", "Import générique - Blue (à classer)"),
)

# Types Green alignés sur les formulaires réellement acceptés par l’API ERP
# et les tables principales déclarées dans le schéma Prisma de l’ERP.
GREEN_ERP_IMPORT_TYPES = (
    ("agro_peasants", "Paysans", "agro_peasants"),
    ("agro_plots", "Parcelles agricoles", "agro_plots"),
    ("agro_plots_admin", "Parcelles administratives", "agro_plots"),
    ("trainings_peasants", "Formations des paysans", "trainings_peasants"),
    ("agro_plantations", "Plantations", "agro_plantations"),
    ("plantation_regarnissage", "Regarnissage des plantations", "agro_plantations_monitoring"),
    ("agro_plantations_monitoring", "Suivi des plantations", "agro_plantations_monitoring"),
    ("agro_peasants_trackings", "Suivi des paysans", "agro_peasants_trackings"),
    ("agro_plots_trackings", "Suivi des parcelles", "agro_plots_trackings"),
    ("agro_nursery_semis", "Semis de pépinière", "agro_nursery_semis"),
    ("agro_nursery_semis_trackings", "Suivi des semis de pépinière", "agro_nursery_semis_trackings"),
    ("nursery_semis_tracking", "Suivi des semis", "agro_nursery_semis_trackings"),
    ("agro_nursery_get_out", "Sorties de pépinière", "agro_nursery_get_out"),
    ("agro_recorged_pot_item", "Pots rebouchés", "agro_recorged_pot_item"),
    ("inventory_save", "Inventaire", "agro_inventory"),
    ("agro_plant_material_item", "Matières végétales", "agro_plant_material_item"),
    ("agro_inventory_item", "Matériels et outils", "agro_inventory_item"),
    ("agro_customer_order", "Commandes clients agroforesterie", "order_tracking"),
)
GREEN_ERP_SECTION_BY_FORM = {
    "agro_peasants": "Pré-registre",
    "agro_plots": "Pré-registre",
    "agro_plots_admin": "Pré-registre",
    "trainings_peasants": "Pré-registre",
    "agro_plantations": "Gestion des plantations",
    "plantation_regarnissage": "Gestion des plantations",
    "agro_plantations_monitoring": "Gestion des plantations",
    "agro_peasants_trackings": "Gestion des plantations",
    "agro_plots_trackings": "Gestion des plantations",
    "agro_nursery_semis": "Gestion des pépinières",
    "agro_nursery_semis_trackings": "Gestion des pépinières",
    "nursery_semis_tracking": "Gestion des pépinières",
    "agro_nursery_get_out": "Gestion des pépinières",
    "agro_recorged_pot_item": "Gestion des pépinières",
    "inventory_save": "Gestion des pépinières",
    "agro_plant_material_item": "Gestion des pépinières",
    "agro_inventory_item": "Gestion des pépinières",
    "agro_customer_order": "Commandes clients",
}
GREEN_ERP_FORM_TABLES = {form_code: target_table for form_code, _, target_table in GREEN_ERP_IMPORT_TYPES}
BLUE_ERP_FORM_TABLES = {
    "mangro_plat_drain": "mangro_plat_drain",
    "mangro_land": "mangro_land",
    "mangro_plat_drain_tracking": "mangro_plat_drain_tracking",
    "mangro_outing_nursery": "mangro_outing_nursery",
    "mangro_planter": "mangro_planter",
    "mangro_plantations": "mangro_plantations",
    "mangro_plantations_trackings": "mangro_plantations_trackings",
    "mangro_group_presence": "mangro_group_presence",
    "mangro_customer_order": "order_tracking",
}
ERP_FORM_TABLES = {**GREEN_ERP_FORM_TABLES, **BLUE_ERP_FORM_TABLES}
BLUE_ERP_IMPORT_TYPES = (
    ("mangro_plat_drain", "Plate-bandes de pépinière", "mangro_plat_drain", "Gestion des pépinières"),
    ("mangro_plat_drain_tracking", "Suivi des plate-bandes", "mangro_plat_drain_tracking", "Gestion des pépinières"),
    ("mangro_outing_nursery", "Sorties de pépinière", "mangro_outing_nursery", "Gestion des pépinières"),
    ("mangro_land", "Terrains à restaurer", "mangro_land", "Terrain à restaurer"),
    ("mangro_plantations", "Plantations Mangrove", "mangro_plantations", "Gestion des plantations"),
    ("mangro_plantations_trackings", "Suivis des plantations", "mangro_plantations_trackings", "Gestion des plantations"),
    ("mangro_group_presence", "Présence des groupes de plantation", "mangro_group_presence", "Gestion des plantations"),
    ("mangro_planter", "Informations planteurs", "mangro_planter", "Informations planteurs"),
    ("mangro_customer_order", "Commandes clients Mangrove", "order_tracking", "Commandes clients"),
)
BLUE_ERP_SECTION_BY_FORM = {form_code: section for form_code, _, _, section in BLUE_ERP_IMPORT_TYPES}
ERP_FORM_SECTION_BY_CODE = {**GREEN_ERP_SECTION_BY_FORM, **BLUE_ERP_SECTION_BY_FORM}
BLUE_ERP_FORM_FIELDS = {
    "mangro_plat_drain": ["code", "production_capacity", "sowing_date", "planting_date", "reupholstry_date", "quantity", "quantity_available", "nbr_plant_replaced", "quantity_repique", "quantity_rebouche", "responsable", "grid", "specieId", "siteId"],
    "mangro_plat_drain_tracking": ["date", "nbr_death", "nbr_refilled", "average_number", "average_height", "responsable", "technician_id", "platDrainId", "tracking_data"],
    "mangro_outing_nursery": ["release_date", "nbr_remaining", "nbr_output", "allocation_plot", "plat_drain_id", "specie_id", "planting_id"],
    "mangro_land": ["code", "land_grid", "surface", "mangrove_class", "site_id", "state_restore_land", "photos", "is_recipient_polygon", "file_path", "specie", "submers_time", "cause", "explanation_cause", "explanation_use", "abundance", "repartition", "age"],
    "mangro_plantations": ["code", "surface", "origin", "customer", "plantation_type", "session", "isFinished", "planting_date_begin", "planting_date_end", "customer_id", "grid", "polygon_grid", "order_id", "land_id", "groups", "species"],
    "mangro_plantations_trackings": ["planting_id", "specie_id", "polygon_grid", "technician", "tracking_point", "tracking_date", "number_refilled", "average_number", "average_height", "alived_number", "dead_number", "node_number", "lateral_branch_number", "average_diameter", "crown_length", "crown_width"],
    "mangro_group_presence": ["planting_group_id", "planter_id", "isPresent"],
    "mangro_planter": ["code", "firstname", "lastname", "genre", "phone", "member_since", "collaboration_beginning", "dob", "martial_status", "cin_number", "activity", "address", "category", "photo", "group_id"],
    "mangro_customer_order": ["plantation_type", "project_type", "agro_type", "site_id", "plot_id", "location", "tree_ordered", "state", "plantation_date", "surface", "customer_id"],
}


def erp_form_for_data_type(data_type):
    configured_form = (data_type.erp_endpoint or "").strip()
    if configured_form:
        return configured_form
    if data_type.code in ERP_FORM_TABLES:
        return data_type.code
    return ""


def ensure_green_erp_data_types(destinations=None):
    """Register the real Green ERP destinations so files can be mapped first."""
    from .domain_models import DataType

    data_types = []
    destination_types = (
        [
            (item["code"], item["name"], item["target_table"])
            for item in destinations
            if item.get("department") == "GREEN" and item.get("actual_table_found")
        ]
        if destinations is not None
        else list(GREEN_ERP_IMPORT_TYPES)
    )
    tables_by_form = {form_code: target_table for form_code, _name, target_table in destination_types}
    for order, (form_code, name, target_table) in enumerate(destination_types, start=1):
        data_type, created = DataType.objects.get_or_create(
            code=form_code,
            defaults={
                "name": name,
                "department": "GREEN",
                "erp_target_table": target_table,
                "erp_endpoint": form_code,
                "erp_read_endpoint": "",
                "integration_order": order,
                "active": True,
            },
        )
        if not created:
            changed_fields = []
            if data_type.department != "GREEN":
                data_type.department = "GREEN"
                changed_fields.append("department")
            if not data_type.erp_endpoint or data_type.erp_endpoint not in tables_by_form:
                data_type.erp_endpoint = form_code
                changed_fields.append("erp_endpoint")
            selected_table = tables_by_form[data_type.erp_endpoint]
            if data_type.erp_target_table != selected_table:
                data_type.erp_target_table = selected_table
                changed_fields.append("erp_target_table")
            if not data_type.active:
                data_type.active = True
                changed_fields.append("active")
            if changed_fields:
                data_type.save(update_fields=changed_fields)
        data_types.append(data_type)
    return data_types


def ensure_blue_erp_data_types(destinations=None):
    """Register the Mangrove forms grouped by the five ERP screens."""
    from .domain_models import DataType

    data_types = []
    destination_types = (
        [
            (item["code"], item["name"], item["target_table"], item.get("section", "Autres"))
            for item in destinations
            if item.get("department") == "BLUE" and item.get("actual_table_found")
        ]
        if destinations is not None
        else list(BLUE_ERP_IMPORT_TYPES)
    )
    tables_by_form = {form_code: target_table for form_code, _name, target_table, _section in destination_types}
    for order, (form_code, name, target_table, _section) in enumerate(destination_types, start=1):
        data_type, created = DataType.objects.get_or_create(
            code=form_code,
            defaults={
                "name": name,
                "department": "BLUE",
                "erp_target_table": target_table,
                "erp_endpoint": form_code,
                "erp_read_endpoint": "",
                "integration_order": order,
                "active": True,
            },
        )
        if not created:
            changed_fields = []
            if data_type.department != "BLUE":
                data_type.department = "BLUE"
                changed_fields.append("department")
            if not data_type.erp_endpoint or data_type.erp_endpoint not in tables_by_form:
                data_type.erp_endpoint = form_code
                changed_fields.append("erp_endpoint")
            selected_table = tables_by_form[data_type.erp_endpoint]
            if data_type.erp_target_table != selected_table:
                data_type.erp_target_table = selected_table
                changed_fields.append("erp_target_table")
            if not data_type.active:
                data_type.active = True
                changed_fields.append("active")
            if changed_fields:
                data_type.save(update_fields=changed_fields)
        data_types.append(data_type)
    return data_types


def _department(value):
    return {
        "BLUE": Department.MANGROVE,
        "GREEN": Department.REFORESTATION,
        Department.MANGROVE: Department.MANGROVE,
        Department.REFORESTATION: Department.REFORESTATION,
    }.get(value)


def _belongs_to_bondy_drive(metadata):
    owners = metadata.get("owners") or []
    if owners:
        return any(
            str(owner.get("emailAddress", "")).lower().endswith("@bondy.earth")
            for owner in owners
        )
    return bool(metadata.get("driveId"))


def ensure_generic_import_types():
    from .domain_models import DataType

    return {
        department: DataType.objects.get_or_create(
            code=f"{GENERIC_IMPORT_PREFIX}{department}",
            defaults={
                "name": name,
                "department": department,
                "erp_target_table": "DONNEES_A_CLASSER",
                "erp_endpoint": "",
                "integration_order": 9999,
                "active": True,
            },
        )[0]
        for department, name in GENERIC_IMPORT_DEPARTMENTS
    }


def is_generic_import_type(data_type):
    return data_type.code.startswith(GENERIC_IMPORT_PREFIX)


def _headers_and_rows(values, header_row):
    header_index = header_row - 1
    if header_index >= len(values):
        return [], []
    headers = [str(value).strip() if value is not None else "" for value in values[header_index]]
    if not any(headers):
        return [], []
    data_rows = values[header_index + 1:]
    column_count = max(
        len(headers),
        max((len(row) for row in data_rows), default=0),
    )
    headers.extend([""] * (column_count - len(headers)))
    seen_headers = set()
    duplicate_headers = set()
    for header in headers:
        if header in seen_headers and header:
            duplicate_headers.add(header)
        seen_headers.add(header)
    if duplicate_headers:
        raise ValueError(
            "Les en-têtes de colonnes doivent être uniques : "
            + ", ".join(sorted(duplicate_headers))
            + "."
        )
    seen_headers.update(header for header in headers if header)
    for column_index, header in enumerate(headers):
        if header or not any(
            column_index < len(row) and row[column_index] not in (None, "")
            for row in data_rows
        ):
            continue
        generated_header = f"__unmapped_column_{column_index + 1}"
        while generated_header in seen_headers:
            generated_header += "_"
        headers[column_index] = generated_header
        seen_headers.add(generated_header)

    rows = []
    for row in data_rows:
        if not any(value not in (None, "") for value in row):
            continue
        rows.append({
            header: row[index] if index < len(row) else ""
            for index, header in enumerate(headers)
            if header
        })
    return headers, rows


def _header_row_offset(values):
    if len(values) < 2:
        return 0

    title_row, candidate_headers = values[:2]
    title_count = sum(value not in (None, "") for value in title_row)
    header_values = [
        value for value in candidate_headers
        if value not in (None, "")
    ]
    minimum_header_values = max(3, (len(candidate_headers) * 7 + 9) // 10)
    if (
        title_count > max(2, int(len(title_row) * 0.2))
        or len(header_values) < minimum_header_values
        or any(not isinstance(value, str) for value in header_values)
    ):
        return 0

    normalized_headers = [value.strip().casefold() for value in header_values]
    if (
        any(not value for value in normalized_headers)
        or len(set(normalized_headers)) != len(normalized_headers)
    ):
        return 0
    return 1


def _read_google_sheet(account, file_id, tab):
    safe_tab = tab.tab_name.replace("'", "''")
    result = _read_complete_google_sheet(account, file_id, safe_tab, tab.header_row)
    if result is None:
        return None
    values = result.get("values", [])
    header_offset = _header_row_offset(values)
    if header_offset:
        tab.header_row += header_offset
        if isinstance(tab, SourceTab):
            tab.save(update_fields=["header_row"])
    return _headers_and_rows(values, header_offset + 1)


def _read_complete_google_sheet(account, file_id, safe_tab_name, first_row):
    values = []
    start_row = first_row
    while True:
        end_row = start_row + GOOGLE_SHEET_PAGE_ROWS - 1
        result = read_sheet_values(
            account,
            file_id,
            f"'{safe_tab_name}'!{start_row}:{end_row}",
        )
        if result is None:
            return None
        page_values = result.get("values", [])
        values.extend(page_values)
        if len(page_values) < GOOGLE_SHEET_PAGE_ROWS:
            return {"values": values}
        start_row = end_row + 1


def _read_uploaded_sheet(content, extension, tab):
    if len(content) > MAX_FILE_BYTES:
        raise ValueError("Le fichier dépasse la limite de taille autorisée.")
    if extension == ".csv":
        text = content.decode("utf-8-sig")
        values = list(csv.reader(io.StringIO(text)))
        return _headers_and_rows(values, tab.header_row)

    if extension == ".xls":
        try:
            workbook = xlrd.open_workbook(file_contents=content, on_demand=True)
        except xlrd.biffh.XLRDError as error:
            raise ValueError("Le fichier Excel ancien format est illisible.") from error
        try:
            if tab.tab_name not in workbook.sheet_names():
                return [], []
            sheet = workbook.sheet_by_name(tab.tab_name)
            values = [
                [sheet.cell_value(row_index, col_index) for col_index in range(sheet.ncols)]
                for row_index in range(
                    tab.header_row - 1,
                    sheet.nrows,
                )
            ]
            return _headers_and_rows(values, 1)
        finally:
            workbook.release_resources()

    workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        if tab.tab_name not in workbook.sheetnames:
            return [], []
        sheet = workbook[tab.tab_name]
        # Excel files can carry an incorrect worksheet dimension (for example,
        # A1:B2 even though the XML contains more rows). In read-only mode
        # openpyxl trusts that dimension, so reset it and stream the actual rows.
        sheet.reset_dimensions()
        rows = list(sheet.iter_rows(
            min_row=tab.header_row,
            values_only=True,
        ))
        return _headers_and_rows(rows, 1)
    finally:
        workbook.close()


def _import_rows(source, tab, source_reference, file_name, rows, user, original_rows=None, ai_results=None):
    department = _department(tab.data_type.department)
    if not department:
        logger.warning("Département de source non pris en charge pour %s.", source.pk)
        return False
    if not rows:
        return False
    original_rows = original_rows if original_rows is not None else rows
    if len(original_rows) != len(rows):
        raise ValueError("Le nettoyage IA ne doit pas ajouter ou supprimer des lignes.")

    with transaction.atomic():
        if ImportSession.objects.filter(source_reference=source_reference).exists():
            return False
        started_at = timezone.now()
        synchronization = Synchronization.objects.create(
            google_source=source,
            trigger=SyncTrigger.SCHEDULED,
            started_at=started_at,
            finished_at=started_at,
            status=SyncStatus.IMPORT_CREATED,
        )
        import_job = ImportJob.objects.create(
            synchronization=synchronization,
            google_source=source,
            code=f"IMP-{uuid.uuid4().hex}",
            google_revision=source.last_revision or None,
            started_at=started_at,
            finished_at=started_at,
            status=ImportStatus.TO_VALIDATE,
            total_rows=len(rows),
            new_rows=len(rows),
            modified_rows=0,
            error_rows=0,
        )
        session = ImportSession.objects.create(
            file_name=file_name[:255],
            google_source=source,
            data_type=tab.data_type,
            source_reference=source_reference[:500],
            import_job=import_job,
            department=department,
            status=SessionStatus.IN_REVIEW,
            total_rows=len(rows),
            created_by=user,
        )
        portal_user = PortalUser.objects.filter(email__iexact=user.email).first()
        if not portal_user:
            raise ValueError("Le profil Bondy de l'utilisateur n'est pas configuré.")
        ImportedRow.objects.bulk_create([
            ImportedRow(
                import_job=import_job,
                source_tab=tab,
                row_number=tab.header_row + offset + 1,
                original_values=original_rows[offset],
                row_fingerprint=hashlib.sha256(
                    json.dumps(original_rows[offset], sort_keys=True, default=str).encode("utf-8")
                ).hexdigest(),
                status=ImportedRowStatus.NEW,
            )
            for offset, row in enumerate(rows)
        ], batch_size=500)
        imported_rows = {
            imported.row_number: imported
            for imported in ImportedRow.objects.filter(import_job=import_job)
        }
        ImportRow.objects.bulk_create([
            ImportRow(
                session=session,
                row_number=index,
                raw_data=row,
                normalized_data={},
                imported_row=imported_rows[index],
            )
            for index, row in enumerate(rows, start=tab.header_row + 1)
        ], batch_size=500)
        if ai_results:
            ai_model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
            Processing.objects.bulk_create([
                Processing(
                    import_job=import_job,
                    imported_row=imported_rows[tab.header_row + offset + 1],
                    data_type=tab.data_type,
                    mode=ProcessingMode.AI,
                    confidence_score=result["confidence"],
                    proposed_mapping={
                        "suggested_values": rows[offset],
                        "original_values": original_rows[offset],
                        "changes": result["changes"],
                        "issues": result["issues"],
                    },
                    ai_model=ai_model,
                    status=ProcessingStatus.PROPOSED,
                    processed_at=started_at,
                )
                for offset, result in enumerate(ai_results)
                if result["changes"] or result["issues"]
            ], batch_size=500)
        Validation.objects.create(
            import_job=import_job,
            validated_by=portal_user,
            status=ValidationStatus.PENDING,
        )
    return session.pk


def _process_tab_content(source, tab, ref, file_name, content, extension, user):
    headers, rows = _read_uploaded_sheet(content, extension, tab)
    if not headers:
        return False
    fingerprint = hashlib.sha256(content).hexdigest()[:24]
    reference = _source_reference(source, ref, tab, fingerprint)
    return _import_rows(source, tab, reference, file_name, rows, user)


def _source_reference(source, ref, tab, fingerprint):
    value = f"{source.pk}:{ref}:{tab.pk}:{fingerprint}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _clean_rows_for_import(file_name, headers, rows, data_type):
    schema = {
        "code": data_type.code,
        "name": data_type.name,
        "department": data_type.department,
        "mappings": list(
            data_type.mappings.filter(active=True).values(
                "source_column", "target_field", "value_type", "required", "transformation"
            )
        ),
        "rules": list(
            data_type.rules.filter(active=True).values(
                "field_name", "rule_type", "parameters", "severity"
            )
        ),
    }
    cleaned = [dict(row) for row in rows]
    results = [{"values": dict(row), "confidence": 0.0, "changes": [], "issues": []} for row in rows]
    for start in range(0, len(rows), AI_CLEAN_BATCH_SIZE):
        batch = rows[start:start + AI_CLEAN_BATCH_SIZE]
        suggestions = clean_spreadsheet_rows(file_name, headers, batch, schema)
        for offset, suggestion in enumerate(suggestions):
            index = start + offset
            results[index] = suggestion
            if suggestion["confidence"] >= 0.95 and set(suggestion["changes"]).issubset(headers):
                cleaned[index] = suggestion["values"]
    return cleaned, results


def _get_discovered_content(account, item_id, item_kind, header_row=1, header_rows=None):
    if item_kind == GoogleSourceType.GMAIL_ATTACHMENT:
        try:
            message_id, attachment_id = item_id.split(":", 1)
        except ValueError as error:
            raise ValueError("Identifiant de pièce jointe Gmail invalide.") from error
        message = get_gmail_message(account, message_id)
        if not message:
            raise ValueError("Le message Gmail n'est plus accessible.")
        sender = next(
            (
                header.get("value", "")
                for header in message.get("payload", {}).get("headers", [])
                if header.get("name", "").lower() == "from"
            ),
            "",
        )
        if not parseaddr(sender)[1].lower().endswith("@bondy.earth"):
            raise ValueError("Seules les pièces jointes envoyées depuis le domaine Bondy sont acceptées.")
        stack = list(message.get("payload", {}).get("parts", []))
        file_name = ""
        while stack:
            part = stack.pop()
            stack.extend(part.get("parts", []))
            if part.get("body", {}).get("attachmentId") == attachment_id:
                file_name = part.get("filename", "")
                break
        extension = "." + file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
        if extension not in SPREADSHEET_EXTENSIONS:
            raise ValueError("Cette pièce jointe n'est pas un fichier Excel ou CSV pris en charge.")
        content = get_gmail_attachment(account, message_id, attachment_id)
        if content is None:
            raise ValueError("La pièce jointe Gmail n'a pas pu être téléchargée.")
        return file_name, extension, content, None

    metadata = get_drive_file(account, item_id)
    if not metadata or not _belongs_to_bondy_drive(metadata):
        raise ValueError("Ce fichier n'est plus accessible ou n'appartient pas à l'espace Bondy.")
    if item_kind == GoogleSourceType.GOOGLE_SHEET:
        if metadata.get("mimeType") != GOOGLE_SHEET_MIME:
            raise ValueError("Le fichier sélectionné n'est pas une feuille Google.")
        spreadsheet = get_spreadsheet_metadata(account, item_id)
        tabs = (spreadsheet or {}).get("sheets", [])
        if not tabs:
            raise ValueError("Cette feuille Google ne contient aucun onglet accessible.")
        sheet_data = []
        header_rows = header_rows if header_rows is not None else {}
        for sheet in sorted(
            tabs,
            key=lambda item: item.get("properties", {}).get("index", 0),
        ):
            tab_name = sheet.get("properties", {}).get("title", "")
            if not tab_name:
                continue
            safe_tab = tab_name.replace("'", "''")
            tab_header_row = (header_rows or {}).get(tab_name, header_row)
            values = _read_complete_google_sheet(account, item_id, safe_tab, tab_header_row)
            if values is None:
                raise ValueError(f"Impossible de lire l'onglet « {tab_name} ».")
            sheet_values = values.get("values", [])
            header_offset = _header_row_offset(sheet_values)
            headers, rows = _headers_and_rows(sheet_values, header_offset + 1)
            header_rows[tab_name] = tab_header_row + header_offset
            if headers:
                sheet_data.append((tab_name, headers, rows))
        if not sheet_data:
            raise ValueError("Aucune feuille ne contient une ligne d'en-tête exploitable.")
        return metadata.get("name", "Google Sheet"), "", None, sheet_data

    file_name = metadata.get("name", "Fichier Excel")
    extension = "." + file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    if extension not in SPREADSHEET_EXTENSIONS:
        raise ValueError("Ce fichier n'est pas un fichier Excel ou CSV pris en charge.")
    content = download_drive_file(account, item_id)
    if content is None:
        raise ValueError("Le fichier Drive n'a pas pu être téléchargé.")
    return file_name, extension, content, None


def preview_discovered_file(account, item_id, item_kind):
    file_name, extension, content, sheet_data = _get_discovered_content(account, item_id, item_kind)
    if sheet_data:
        tab_name, headers, rows = sheet_data[0]
        return {"file_name": file_name, "tab_name": tab_name, "headers": headers, "rows": rows[:5]}
    tab_name = _first_tab_name(content, extension)
    tab = SimpleNamespace(tab_name=tab_name, header_row=1)
    headers, rows = _read_uploaded_sheet(content, extension, tab)
    return {"file_name": file_name, "tab_name": tab_name, "headers": headers, "rows": rows[:5]}


def _tabs_for_spreadsheet(source, account, tabs, spreadsheet_id):
    spreadsheet = get_spreadsheet_metadata(account, spreadsheet_id)
    if spreadsheet is None:
        # Still process explicitly configured tabs if metadata is temporarily
        # unavailable; this preserves collection while attempting discovery.
        return list(tabs)
    template_tab = tabs[0] if tabs else None
    sheet_names = []
    for item in sorted(
        spreadsheet.get("sheets", []),
        key=lambda item: item.get("properties", {}).get("index", 0),
    ):
        name = item.get("properties", {}).get("title", "")
        if not name:
            continue
        sheet_names.append(name)
        if not source.tabs.filter(tab_name=name).exists() and template_tab:
            SourceTab.objects.create(
                google_source=source,
                data_type=template_tab.data_type,
                tab_name=name,
                header_row=template_tab.header_row,
                active=True,
            )
    tabs_by_name = {tab.tab_name: tab for tab in source.tabs.select_related("data_type").all()}
    return [tabs_by_name[name] for name in sheet_names if name in tabs_by_name]


def _sheet_source(source, account, tabs, user):
    created = 0
    failed = 0
    tabs = _tabs_for_spreadsheet(source, account, tabs, source.google_file_id)
    if tabs is None:
        return created, failed + 1
    for tab in tabs:
        if not tab.active or not tab.data_type.active:
            continue
        result = _read_google_sheet(account, source.google_file_id, tab)
        if result is None:
            failed += 1
            continue
        headers, rows = result
        if not headers:
            continue
        fingerprint = hashlib.sha256(
            json.dumps(rows, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:24]
        ref = _source_reference(source, source.google_file_id, tab, fingerprint)
        if _import_rows(source, tab, ref, f"{source.source_name} — {tab.tab_name}", rows, user):
            created += 1
    return created, failed


def _drive_folder_source(source, account, tabs, user):
    query = f"'{source.google_file_id}' in parents and trashed = false"
    created = failed = 0
    page_token = None
    while True:
        result = list_drive_files(account, page_size=1000, query=query, page_token=page_token)
        if result is None:
            return created, failed + 1
        for file in result.get("files", []):
            name = file.get("name", "fichier Google")
            file_id = file.get("id")
            mime_type = file.get("mimeType")
            if not file_id:
                continue
            if not _belongs_to_bondy_drive(file):
                logger.warning("Fichier Drive ignoré : propriétaire Bondy non confirmé (%s).", file_id)
                failed += 1
                continue
            if mime_type == GOOGLE_SHEET_MIME:
                spreadsheet_tabs = _tabs_for_spreadsheet(source, account, tabs, file_id)
                if spreadsheet_tabs is None:
                    failed += 1
                    continue
                for tab in spreadsheet_tabs:
                    sheet = _read_google_sheet(account, file_id, tab)
                    if sheet is None:
                        failed += 1
                        continue
                    headers, rows = sheet
                    if not headers:
                        continue
                    revision = file.get("modifiedTime", "current")
                    ref = _source_reference(source, f"{file_id}:{revision}", tab, "sheet")
                    if _import_rows(source, tab, ref, f"{name} — {tab.tab_name}", rows, user):
                        created += 1
                continue

            extension = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
            if extension not in SPREADSHEET_EXTENSIONS or mime_type not in EXCEL_MIMES:
                continue
            content = download_drive_file(account, file_id)
            if content is None:
                failed += 1
                continue
            for tab in tabs:
                try:
                    if _process_tab_content(source, tab, file_id, name, content, extension, user):
                        created += 1
                except (UnicodeDecodeError, csv.Error, ValueError, zipfile.BadZipFile, OSError):
                    logger.warning("Fichier Drive ignoré car son contenu est illisible: %s", file_id)
                    failed += 1
                    break
        page_token = result.get("nextPageToken")
        if not page_token:
            break
    return created, failed


def _drive_single_file_source(source, account, tabs, user):
    file_id = source.google_file_id.split(":", 1)[1]
    metadata = get_drive_file(account, file_id)
    if not metadata or not _belongs_to_bondy_drive(metadata):
        return 0, 1
    name = metadata.get("name", source.source_name)
    extension = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if extension not in SPREADSHEET_EXTENSIONS:
        return 0, 1
    content = download_drive_file(account, file_id)
    if content is None:
        return 0, 1
    created = failed = 0
    for tab in tabs:
        try:
            if _process_tab_content(source, tab, file_id, name, content, extension, user):
                created += 1
        except (UnicodeDecodeError, csv.Error, ValueError, zipfile.BadZipFile, OSError):
            failed += 1
    return created, failed


def _gmail_single_attachment_source(source, account, tabs, user):
    parts = source.google_file_id.split(":", 3)
    if len(parts) != 4 or parts[1] != "gmail-attachment":
        return 0, 1
    _, _, message_id, attachment_id = parts
    message = get_gmail_message(account, message_id)
    if not message:
        return 0, 1
    sender = next(
        (
            header.get("value", "")
            for header in message.get("payload", {}).get("headers", [])
            if header.get("name", "").lower() == "from"
        ),
        "",
    )
    if not parseaddr(sender)[1].lower().endswith("@bondy.earth"):
        return 0, 1
    stack = list(message.get("payload", {}).get("parts", []))
    file_name = ""
    while stack:
        part = stack.pop()
        stack.extend(part.get("parts", []))
        if part.get("body", {}).get("attachmentId") == attachment_id:
            file_name = part.get("filename", "")
            break
    extension = "." + file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    if extension not in SPREADSHEET_EXTENSIONS:
        return 0, 1
    content = get_gmail_attachment(account, message_id, attachment_id)
    if content is None:
        return 0, 1
    created = failed = 0
    for tab in tabs:
        try:
            if _process_tab_content(
                source, tab, f"{message_id}:{attachment_id}", file_name, content, extension, user
            ):
                created += 1
        except (UnicodeDecodeError, csv.Error, ValueError, zipfile.BadZipFile, OSError):
            failed += 1
    return created, failed


def _gmail_source(source, account, tabs, user):
    query = f"({source.google_file_id}) from:(bondy.earth) has:attachment"
    created = failed = 0
    page_token = None
    while True:
        result = list_gmail_messages(account, max_results=100, query=query, page_token=page_token)
        if result is None:
            return created, failed + 1
        for message_stub in result.get("messages", []):
            message_id = message_stub.get("id")
            if not message_id:
                continue
            message = get_gmail_message(account, message_id)
            if message is None:
                failed += 1
                continue
            sender = next(
                (
                    header.get("value", "")
                    for header in message.get("payload", {}).get("headers", [])
                    if header.get("name", "").lower() == "from"
                ),
                "",
            )
            sender_email = parseaddr(sender)[1].lower()
            if not sender_email.endswith("@bondy.earth"):
                continue
            parts = message.get("payload", {}).get("parts", [])
            stack = list(parts)
            while stack:
                part = stack.pop()
                stack.extend(part.get("parts", []))
                name = part.get("filename", "")
                extension = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
                attachment_id = part.get("body", {}).get("attachmentId")
                if extension not in SPREADSHEET_EXTENSIONS or not attachment_id:
                    continue
                content = get_gmail_attachment(account, message_id, attachment_id)
                if content is None:
                    failed += 1
                    continue
                for tab in tabs:
                    try:
                        ref = f"{message_id}:{attachment_id}"
                        if _process_tab_content(source, tab, ref, name, content, extension, user):
                            created += 1
                    except (UnicodeDecodeError, csv.Error, ValueError, zipfile.BadZipFile, OSError):
                        logger.warning("Pièce jointe Gmail ignorée car illisible: %s", message_id)
                        failed += 1
                        break
        page_token = result.get("nextPageToken")
        if not page_token:
            break
    return created, failed


def discover_google_files(account):
    files = []
    warnings = []
    page_token = None
    drive_query = (
        "trashed = false and ("
        "mimeType = 'application/vnd.google-apps.spreadsheet' or "
        "mimeType = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' or "
        "mimeType = 'application/vnd.ms-excel' or "
        "mimeType = 'application/vnd.ms-excel.sheet.macroEnabled.12' or "
        "mimeType = 'text/csv' or "
        "name contains '.xlsx' or name contains '.xlsm' or "
        "name contains '.xls' or name contains '.csv')"
    )
    while True:
        result = list_drive_files(
            account,
            page_size=100,
            query=drive_query,
            page_token=page_token,
            include_shared_drives=True,
        )
        if result is None:
            warnings.append(
                "Drive/Sheets n'a pas répondu. Vérifiez l'autorisation Google Drive et réessayez."
            )
            break
        for item in result.get("files", []):
            file_id = item.get("id")
            if not file_id or not _belongs_to_bondy_drive(item):
                continue
            name = item.get("name", "Fichier Google")
            mime_type = item.get("mimeType")
            extension = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
            is_sheet = mime_type == GOOGLE_SHEET_MIME
            if not is_sheet and extension not in SPREADSHEET_EXTENSIONS and mime_type not in EXCEL_MIMES:
                continue
            discovered = {
                "id": file_id,
                "name": name,
                "kind": GoogleSourceType.GOOGLE_SHEET if is_sheet else GoogleSourceType.DRIVE_FILE,
                "location": "Google Sheets" if is_sheet else "Google Drive",
                "modified_at": item.get("modifiedTime"),
                "tab_name": "",
            }
            files.append(discovered)
        page_token = result.get("nextPageToken")
        if not page_token:
            break

    gmail_query = (
        "from:(bondy.earth) has:attachment "
        "{filename:xlsx filename:xlsm filename:xls filename:csv}"
    )
    page_token = None
    while True:
        result = list_gmail_messages(account, max_results=100, query=gmail_query, page_token=page_token)
        if result is None:
            warnings.append(
                "Gmail n'a pas répondu. Vérifiez l'autorisation Gmail et réessayez."
            )
            break
        message_stubs = [stub for stub in result.get("messages", []) if stub.get("id")]
        with ThreadPoolExecutor(max_workers=8) as executor:
            messages = executor.map(
                get_gmail_message,
                [account] * len(message_stubs),
                [stub["id"] for stub in message_stubs],
            )
            for stub, message in zip(message_stubs, messages):
                message_id = stub["id"]
                if not message:
                    warnings.append("Certains messages Gmail n'ont pas pu être consultés.")
                    continue
                sender = next(
                    (
                        header.get("value", "")
                        for header in message.get("payload", {}).get("headers", [])
                        if header.get("name", "").lower() == "from"
                    ),
                    "",
                )
                if not parseaddr(sender)[1].lower().endswith("@bondy.earth"):
                    continue
                stack = list(message.get("payload", {}).get("parts", []))
                while stack:
                    part = stack.pop()
                    stack.extend(part.get("parts", []))
                    name = part.get("filename", "")
                    attachment_id = part.get("body", {}).get("attachmentId")
                    extension = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
                    if extension not in SPREADSHEET_EXTENSIONS or not attachment_id:
                        continue
                    files.append({
                        "id": f"{message_id}:{attachment_id}",
                        "name": name,
                        "kind": GoogleSourceType.GMAIL_ATTACHMENT,
                        "location": "Gmail",
                        "modified_at": message.get("internalDate"),
                        "tab_name": "",
                    })
        page_token = result.get("nextPageToken")
        if not page_token:
            break

    return {
        "files": sorted(files, key=lambda item: (item["location"], item["name"].casefold())),
        "warnings": list(dict.fromkeys(warnings)),
    }


def discover_drive_folders(account):
    folders = []
    files = []
    warnings = []
    queries = (
        ("folders", "trashed = false and mimeType = 'application/vnd.google-apps.folder'"),
        (
            "files",
            "trashed = false and ("
            "mimeType = 'application/vnd.google-apps.spreadsheet' or "
            "mimeType = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' or "
            "mimeType = 'application/vnd.ms-excel' or "
            "mimeType = 'application/vnd.ms-excel.sheet.macroEnabled.12' or "
            "mimeType = 'text/csv' or "
            "name contains '.xlsx' or name contains '.xlsm' or "
            "name contains '.xls' or name contains '.csv')"
        ),
    )
    for kind, query in queries:
        page_token = None
        while True:
            result = list_drive_files(
                account,
                page_size=100,
                query=query,
                page_token=page_token,
                include_shared_drives=True,
            )
            if result is None:
                warnings.append(
                    "Le catalogue Drive est partiel : Google Drive n'a pas répondu ou la requête a expiré. "
                    "Réessayez avec « Actualiser Drive »."
                )
                break
            for item in result.get("files", []):
                item_id = item.get("id")
                if not item_id or not _belongs_to_bondy_drive(item):
                    continue
                parents = item.get("parents") or []
                if kind == "folders":
                    folders.append({
                        "id": item_id,
                        "name": item.get("name", "Dossier sans nom"),
                        "parent_id": parents[0] if parents else None,
                    })
                    continue
                name = item.get("name", "Fichier Google")
                mime_type = item.get("mimeType")
                extension = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
                is_sheet = mime_type == GOOGLE_SHEET_MIME
                if not is_sheet and extension not in SPREADSHEET_EXTENSIONS and mime_type not in EXCEL_MIMES:
                    continue
                files.append({
                    "id": item_id,
                    "name": name,
                    "kind": GoogleSourceType.GOOGLE_SHEET if is_sheet else GoogleSourceType.DRIVE_FILE,
                    "modified_at": item.get("modifiedTime"),
                    "parent_id": parents[0] if parents else None,
                })
            page_token = result.get("nextPageToken")
            if result.get("incompleteSearch"):
                warnings.append(
                    "Google Drive indique que la recherche de cette page est incomplète."
                )
            if not page_token:
                break
    return {
        "folders": sorted(folders, key=lambda item: item["name"].casefold()),
        "files": sorted(files, key=lambda item: item["name"].casefold()),
        "warnings": list(dict.fromkeys(warnings)),
    }


def _first_tab_name(content, extension):
    if len(content) > MAX_FILE_BYTES:
        raise ValueError("Le fichier dépasse la limite de taille autorisée.")
    if extension == ".csv":
        content.decode("utf-8-sig")
        return "CSV"
    if extension == ".xls":
        try:
            workbook = xlrd.open_workbook(file_contents=content, on_demand=True)
        except xlrd.biffh.XLRDError as error:
            raise ValueError("Le fichier Excel ancien format est illisible.") from error
        try:
            if not workbook.sheet_names():
                raise ValueError("Le fichier ne contient aucun onglet.")
            return workbook.sheet_names()[0]
        finally:
            workbook.release_resources()
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except (InvalidFileException, OSError, ValueError, zipfile.BadZipFile) as error:
        raise ValueError("Le fichier Excel est illisible.") from error
    try:
        if not workbook.sheetnames:
            raise ValueError("Le fichier ne contient aucun onglet.")
        return workbook.sheetnames[0]
    finally:
        workbook.close()


def import_discovered_file(user, account, item_id, item_kind, data_type, header_row=1, use_ai=False):
    from .domain_models import GoogleSource

    if item_kind not in {
        GoogleSourceType.DRIVE_FILE,
        GoogleSourceType.GOOGLE_SHEET,
        GoogleSourceType.GMAIL_ATTACHMENT,
    }:
        raise ValueError("Type de fichier découvert invalide.")
    if data_type.department not in {"BLUE", "GREEN"}:
        raise ValueError("Le type de données sélectionné n'est pas compatible avec l'importation.")
    if not 1 <= header_row <= 10000:
        raise ValueError("La ligne d'en-tête doit être comprise entre 1 et 10000.")

    is_google_sheet = item_kind == GoogleSourceType.GOOGLE_SHEET
    source_type = item_kind
    if is_google_sheet and item_id.startswith(f"{source_type}:"):
        item_id = item_id[len(source_type) + 1:]
    source_key = (
        f"{source_type}:gmail-attachment:{item_id}"
        if item_kind == GoogleSourceType.GMAIL_ATTACHMENT
        else f"{source_type}:{item_id}"
    )
    if len(source_key) > 255:
        raise ValueError("L'identifiant de ce fichier est trop long pour être enregistré.")
    source = GoogleSource.objects.filter(google_file_id=source_key).first()
    if source is None and is_google_sheet:
        source = GoogleSource.objects.filter(google_file_id=item_id).first()
    if source and source.google_account_id != account.pk:
        raise ValueError("Ce fichier est déjà lié à un autre compte Google.")
    if source and source.source_type != source_type:
        raise ValueError("Cet identifiant Google est déjà enregistré sous un autre type de source.")
    header_rows = dict(source.tabs.values_list("tab_name", "header_row")) if source and is_google_sheet else {}
    file_name, extension, content, sheet_data = _get_discovered_content(
        account, item_id, item_kind, header_row, header_rows
    )
    sheets_to_import = sheet_data if is_google_sheet else None
    tab_name = sheet_data[0][0] if is_google_sheet else _first_tab_name(content, extension)
    if not tab_name:
        raise ValueError("Impossible de déterminer l'onglet à importer.")
    source, _ = GoogleSource.objects.update_or_create(
        google_file_id=source.google_file_id if source else source_key,
        defaults={
            "google_account": account,
            "source_type": source_type,
            "source_name": file_name[:255],
            "department": data_type.department,
            "trigger_mode": SyncTrigger.SCHEDULED,
            "frequency_minutes": 60,
            "active": True,
        },
    )
    if not sheets_to_import:
        sheets_to_import = [(tab_name, *_read_uploaded_sheet(
            content, extension,
            SimpleNamespace(tab_name=tab_name, header_row=header_row),
        ))]

    session_ids = []
    ai_results_all = []
    source_rows_scanned = 0
    for current_tab_name, headers, original_rows in sheets_to_import:
        source_rows_scanned += len(original_rows)
        existing_tab = source.tabs.filter(tab_name=current_tab_name).select_related("data_type").first()
        tab_data_type = (
            existing_tab.data_type
            if existing_tab and existing_tab.active and existing_tab.data_type.active
            else data_type
        )
        tab, _ = source.tabs.update_or_create(
            tab_name=current_tab_name,
            defaults={
                "data_type": tab_data_type,
                "header_row": header_rows.get(
                    current_tab_name,
                    existing_tab.header_row if existing_tab else header_row,
                ),
                "active": True,
            },
        )
        rows = original_rows
        ai_results = None
        if use_ai and original_rows:
            rows, ai_results = _clean_rows_for_import(
                file_name, headers, original_rows, tab_data_type
            )
            ai_results_all.extend(ai_results)
        fingerprint = (
            hashlib.sha256(content).hexdigest()[:24]
            if content is not None
            else hashlib.sha256(
                json.dumps(original_rows, sort_keys=True, default=str).encode("utf-8")
            ).hexdigest()[:24]
        )
        if content is None:
            fingerprint = hashlib.sha256(
                json.dumps([current_tab_name, original_rows], sort_keys=True, default=str).encode("utf-8")
            ).hexdigest()[:24]
        reference = _source_reference(source, item_id, tab, fingerprint)
        session_id = _import_rows(
            source,
            tab,
            reference,
            f"{file_name} — {current_tab_name}" if is_google_sheet else file_name,
            rows,
            user,
            original_rows=original_rows,
            ai_results=ai_results,
        )
        if session_id:
            session_ids.append(session_id)
    source.last_synced_at = timezone.now()
    source.save(update_fields=["last_synced_at"])
    return {
        "outcome": "imported" if session_ids else "no_new_data",
        "sessions_created": len(session_ids),
        "sheets_scanned": len(sheets_to_import),
        "rows_scanned": source_rows_scanned,
        "session_id": session_ids[0] if session_ids else None,
        "session_ids": session_ids,
        "ai_rows_reviewed": len(ai_results_all),
        "ai_rows_changed": sum(bool(item["changes"]) for item in ai_results_all),
        "ai_rows_flagged": sum(bool(item["issues"]) for item in ai_results_all),
        "detail": (
            f"{file_name} : {len(session_ids)} feuille(s) importée(s) avec contrôle des lignes "
            f"et {sum(bool(item['changes']) for item in ai_results_all)} correction(s) IA proposée(s)."
            if session_ids else f"Aucune nouvelle ligne à importer pour {file_name}."
        ),
    }


def _google_sheet_has_unimported_tabs(account, item_id, source):
    """Detect sheets absent from an older import, even if Drive's revision is unchanged."""
    spreadsheet = get_spreadsheet_metadata(account, item_id)
    if not spreadsheet:
        return False
    sheet_names = {
        str(sheet.get("properties", {}).get("title", "")).strip()
        for sheet in spreadsheet.get("sheets", [])
    } - {""}
    if not sheet_names:
        return False
    known_names = set(source.tabs.values_list("tab_name", flat=True))
    return bool(sheet_names - known_names)


def auto_collect_and_process(
    user,
    selected_files=None,
    selected_file_types=None,
    expected_department=None,
):
    from .domain_models import DataType, GoogleSource
    from .google_service import get_google_account_for_user

    if expected_department not in {None, "BLUE", "GREEN"}:
        raise ValueError("Le département de traitement doit être BLUE ou GREEN.")

    account = get_google_account_for_user(user)
    if not account:
        return {
            "outcome": "error",
            "files_scanned": 0,
            "sessions_created": 0,
            "rows_processed": 0,
            "rows_cleaned": 0,
            "errors": 1,
            "warnings": ["Aucun compte Google Workspace Bondy actif n'est lié à cet utilisateur."],
            "detail": "La collecte automatique est impossible sans compte Google Bondy actif.",
        }
    department_codes = [expected_department] if expected_department else ["BLUE", "GREEN"]
    configured_data_types = list(
        DataType.objects.filter(active=True, department__in=department_codes)
        .exclude(code__startswith=GENERIC_IMPORT_PREFIX)
        .prefetch_related("mappings", "rules")
        .order_by("integration_order")
    )
    generic_types = ensure_generic_import_types() if not configured_data_types else {}
    generic_department = expected_department or "GREEN"
    data_types = configured_data_types or [generic_types[generic_department]]
    try:
        ai_available = bool(get_gemini_api_key())
    except AIConfigurationError as error:
        return {
            "outcome": "error",
            "files_scanned": 0,
            "sessions_created": 0,
            "rows_processed": 0,
            "rows_cleaned": 0,
            "errors": 1,
            "warnings": [str(error)],
            "detail": str(error),
        }
    if configured_data_types:
        try:
            require_gemini_configuration()
        except AIConfigurationError as error:
            return {
                "outcome": "error",
                "files_scanned": 0,
                "sessions_created": 0,
                "rows_processed": 0,
                "rows_cleaned": 0,
                "errors": 1,
                "warnings": [str(error)],
                "detail": str(error),
            }
        ai_available = True

    discovery = discover_google_files(account)
    warnings = list(discovery["warnings"])
    if generic_types:
        default_label = "Green" if generic_department == "GREEN" else "Blue"
        warnings.append(
            f"Aucun type métier n'est configuré : les fichiers seront conservés sous {default_label} "
            "dans l'espace de travail sélectionné, sans mapping métier."
        )
        if not ai_available:
            warnings.append(
                "Aucun fournisseur IA n'est configuré ; les lignes seront conservées telles quelles "
                "et traitées avec les contrôles génériques."
            )
    if selected_files is not None:
        selected_keys = {
            (item["kind"], item["id"])
            for item in selected_files
        }
        discovered_files = [
            item for item in discovery["files"]
            if (item["kind"], item["id"]) in selected_keys
        ]
        if not discovered_files:
            warnings.append("Aucun fichier du dossier sélectionné n'est actuellement accessible.")
        discovery["files"] = discovered_files
    selected_type_map = {}
    configured_type_ids = {data_type.pk for data_type in configured_data_types}
    for selection in selected_file_types or []:
        data_type = DataType.objects.filter(
            pk=selection["data_type_id"],
            active=True,
            department__in=department_codes,
        ).first()
        if data_type and (
            (generic_types and is_generic_import_type(data_type))
            or data_type.pk in configured_type_ids
        ):
            selected_type_map[(selection["kind"], selection["id"])] = data_type
    totals = {
        "files_scanned": 0,
        "sessions_created": 0,
        "session_ids": [],
        "rows_processed": 0,
        "rows_cleaned": 0,
        "rows_flagged": 0,
        "rows_in_error": 0,
        "rows_for_review": 0,
        "errors": 0,
        "unclassified": 0,
    }

    for item in discovery["files"]:
        item_kind = item["kind"]
        item_id = item["id"]
        source_key = (
            f"{item_kind}:gmail-attachment:{item_id}"
            if item_kind == GoogleSourceType.GMAIL_ATTACHMENT
            else f"{item_kind}:{item_id}"
        )
        existing_source = GoogleSource.objects.filter(
            google_account=account,
            google_file_id=source_key,
            active=True,
        ).prefetch_related("tabs__data_type").first()
        modified_at = None
        if item.get("modified_at"):
            try:
                if str(item["modified_at"]).isdigit():
                    modified_at = datetime.fromtimestamp(
                        int(item["modified_at"]) / 1000, tz=timezone.get_current_timezone()
                    )
                else:
                    modified_at = datetime.fromisoformat(
                        str(item["modified_at"]).replace("Z", "+00:00")
                    )
            except (ValueError, TypeError, OverflowError):
                modified_at = None
        if existing_source:
            source_is_unchanged = (
                not modified_at
                or (
                    existing_source.last_seen_modified_at
                    and modified_at <= existing_source.last_seen_modified_at
                )
            )
            if source_is_unchanged and not (
                item_kind == GoogleSourceType.GOOGLE_SHEET
                and _google_sheet_has_unimported_tabs(account, item_id, existing_source)
            ):
                continue
        totals["files_scanned"] += 1
        try:
            selected_data_type = selected_type_map.get((item_kind, item_id))
            if existing_source:
                tab = next(
                    (
                        tab for tab in existing_source.tabs.all()
                        if tab.active and tab.data_type.active
                    ),
                    None,
                )
                data_type = tab.data_type if tab else None
                if not data_type:
                    warnings.append(f"{item['name']} : type de données associé introuvable ; fichier ignoré.")
                    totals["unclassified"] += 1
                    continue
                if generic_types:
                    data_type = selected_data_type or generic_types[generic_department]
                elif selected_data_type:
                    data_type = selected_data_type
            else:
                if generic_types:
                    data_type = selected_data_type or generic_types[generic_department]
                elif selected_data_type:
                    data_type = selected_data_type
                else:
                    preview = preview_discovered_file(account, item_id, item_kind)
                    schema = [
                        {
                            "code": data_type.code,
                            "name": data_type.name,
                            "department": data_type.department,
                            "mappings": [
                                {
                                    "source_column": mapping.source_column,
                                    "target_field": mapping.target_field,
                                    "value_type": mapping.value_type,
                                    "required": mapping.required,
                                }
                                for mapping in data_type.mappings.all()
                                if mapping.active
                            ],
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
                        for data_type in data_types
                    ]
                    classification = classify_spreadsheet(
                        preview["file_name"],
                        preview["headers"],
                        preview["rows"],
                        schema,
                    )
                    if (
                        not classification["data_type_code"]
                        or classification["confidence"] < 0.85
                    ):
                        totals["unclassified"] += 1
                        warnings.append(
                            f"{item['name']} : type non déterminé avec suffisamment de confiance "
                            f"({classification['confidence']:.0%}) ; fichier laissé en attente."
                        )
                        continue
                    data_type = next(
                        data_type for data_type in data_types
                        if data_type.code == classification["data_type_code"]
                    )

            if expected_department and data_type.department != expected_department:
                if selected_data_type:
                    data_type = selected_data_type
                else:
                    warnings.append(
                        f"{item['name']} : type associé à un autre département ; fichier ignoré."
                    )
                    totals["unclassified"] += 1
                    continue

            imported = import_discovered_file(
                user,
                account,
                item_id,
                item_kind,
                data_type,
                use_ai=ai_available,
            )
            totals["sessions_created"] += imported["sessions_created"]
            if imported["sessions_created"]:
                totals["rows_cleaned"] += imported["ai_rows_changed"]
                totals["rows_flagged"] += imported["ai_rows_flagged"]
            imported_session_ids = imported.get("session_ids") or (
                [imported["session_id"]] if imported.get("session_id") else []
            )
            for imported_session_id in imported_session_ids:
                totals["session_ids"].append(imported_session_id)
                session = ImportSession.objects.select_related("data_type").get(
                    pk=imported_session_id
                )
                result = process_session(session)
                totals["rows_processed"] += result["rows_processed"]
                totals["rows_in_error"] += result["rows_in_error"]
                totals["rows_for_review"] += result["rows_for_review"]
            imported_source = GoogleSource.objects.filter(
                google_account=account,
                google_file_id=source_key,
            ).first()
            if imported_source and modified_at:
                imported_source.last_seen_modified_at = modified_at
                imported_source.save(update_fields=["last_seen_modified_at"])
        except AIConfigurationError as error:
            totals["errors"] += 1
            warnings.append(str(error))
            break
        except (
            AIServiceError,
            ValueError,
            TypeError,
            OSError,
            zipfile.BadZipFile,
            InvalidFileException,
        ) as error:
            totals["errors"] += 1
            logger.warning(
                "Fichier Google non traité (%s): %s",
                error.__class__.__name__,
                item.get("name", ""),
            )
            warnings.append(f"{item['name']} : {error}")

    if totals["errors"]:
        outcome = "partial" if totals["sessions_created"] else "error"
    elif totals["sessions_created"]:
        outcome = "imported"
    elif totals["unclassified"]:
        outcome = "needs_review"
    elif not discovery["files"]:
        outcome = "no_files"
    else:
        outcome = "no_new_data"
    return {
        **totals,
        "outcome": outcome,
        "warnings": list(dict.fromkeys(warnings)),
        "detail": (
            f"{totals['files_scanned']} fichier(s) nouveau(x) ou modifié(s) analysé(s), "
            f"{totals['sessions_created']} import(s), {totals['rows_processed']} ligne(s) contrôlée(s), "
            f"{totals['rows_cleaned']} correction(s) IA à confiance élevée appliquée(s), "
            f"{totals['rows_flagged']} anomalie(s) signalée(s) par l'IA, "
            f"{totals['rows_in_error']} ligne(s) à corriger et "
            f"{totals['rows_for_review']} ligne(s) à vérifier manuellement par les règles."
        ),
    }


def collect_configured_sources(user, source_type=None, only_due=False):
    from .google_service import get_google_account_for_user
    from .domain_models import GoogleSource

    account = get_google_account_for_user(user)
    if not account:
        return {
            "sources_checked": 0,
            "sessions_created": 0,
            "errors": 1,
            "outcome": "error",
            "detail": "Aucun compte Google Workspace Bondy actif n'est lié à cet utilisateur.",
        }

    sources = GoogleSource.objects.filter(
        google_account=account,
        active=True,
    ).prefetch_related("tabs__data_type")
    if source_type:
        sources = sources.filter(source_type=source_type)

    source_count = sources.count()
    checked = created = errors = 0
    skipped_not_due = skipped_without_tabs = 0
    now = timezone.now()
    for source in sources:
        interval = source.frequency_minutes or 60
        if only_due and source.last_synced_at and source.last_synced_at > now - timedelta(minutes=interval):
            skipped_not_due += 1
            continue
        tabs = [
            tab for tab in source.tabs.all()
            if tab.active and tab.data_type.active and tab.data_type.department in {"BLUE", "GREEN"}
        ]
        if not tabs:
            skipped_without_tabs += 1
            continue
        checked += 1
        try:
            if source.source_type == GoogleSourceType.GOOGLE_SHEET:
                source_created, source_errors = _sheet_source(source, account, tabs, user)
            elif source.source_type == GoogleSourceType.DRIVE_FOLDER:
                source_created, source_errors = _drive_folder_source(source, account, tabs, user)
            elif source.source_type == GoogleSourceType.DRIVE_FILE:
                source_created, source_errors = _drive_single_file_source(source, account, tabs, user)
            elif source.source_type == GoogleSourceType.GMAIL_QUERY:
                source_created, source_errors = _gmail_source(source, account, tabs, user)
            elif source.source_type == GoogleSourceType.GMAIL_ATTACHMENT:
                source_created, source_errors = _gmail_single_attachment_source(source, account, tabs, user)
            else:
                continue
        except (ValueError, TypeError) as error:
            logger.warning("Configuration de source Google invalide (%s).", error.__class__.__name__)
            source_created, source_errors = 0, 1
        if not source_errors:
            source.last_synced_at = now
            source.save(update_fields=["last_synced_at"])
        created += source_created
        errors += source_errors

    if errors:
        outcome = "partial" if checked else "error"
        detail = (
            f"Collecte avec {errors} erreur(s) : {created} nouvelle(s) session(s) créée(s) "
            f"depuis {checked} source(s) consultée(s)."
        )
    elif checked and created:
        outcome = "imported"
        detail = (
            f"Collecte terminée : {created} nouvelle(s) session(s) créée(s) "
            f"depuis {checked} source(s)."
        )
    elif checked:
        outcome = "no_new_data"
        detail = (
            f"{checked} source(s) consultée(s), mais aucune nouvelle session contenant "
            "des lignes n'a été créée."
        )
    elif source_count == 0:
        outcome = "not_configured"
        detail = (
            "Aucune source Google active n'est configurée pour ce compte. "
            "Ajoutez une source dans Traitement > Sources Google avant de lancer la collecte."
        )
    elif only_due and skipped_not_due == source_count:
        outcome = "no_due_sources"
        detail = "Aucune source Google configurée n'est arrivée à échéance."
    else:
        outcome = "not_configured"
        detail = (
            "Aucune source Google active ne possède d'onglet actif associé à un type de données. "
            "Vérifiez la configuration dans Traitement > Sources Google."
        )

    return {
        "sources_checked": checked,
        "sessions_created": created,
        "errors": errors,
        "outcome": outcome,
        "detail": detail,
    }


def process_session(session):
    from .domain_models import FieldMapping, ValidationRule

    if not session.data_type:
        raise ValueError("Cette session ne référence pas de type de données configuré.")

    mappings = list(FieldMapping.objects.filter(data_type=session.data_type, active=True))
    rules = list(ValidationRule.objects.filter(data_type=session.data_type, active=True))
    configured_fields = {
        mapping.source_column
        for mapping in mappings
    } | {
        rule.field_name
        for rule in rules
    }
    rows = list(session.rows.exclude(status=ImportRow.RowStatus.INTEGRATED))
    duplicate_rows = {}
    rows_by_fingerprint = {}
    for row in rows:
        if not row.raw_data:
            continue
        fingerprint = json.dumps(row.raw_data, sort_keys=True, default=str, ensure_ascii=False)
        rows_by_fingerprint.setdefault(fingerprint, []).append(row)
    for duplicate_group in rows_by_fingerprint.values():
        if len(duplicate_group) > 1:
            for row in duplicate_group:
                duplicate_rows[row.pk] = [
                    other.row_number for other in duplicate_group if other.pk != row.pk
                ]

    seen_unique = {}
    valid_count = error_count = review_count = flagged_count = 0
    existing_unique_values = {}
    for rule in rules:
        if rule.rule_type == RuleType.UNIQUE:
            existing_unique_values[rule.pk] = {
                str(data.get(rule.field_name)).strip().casefold()
                for data in NormalizedData.objects.filter(
                    data_type=session.data_type,
                    status__in=[
                        NormalizedDataStatus.VALIDATED,
                        NormalizedDataStatus.APPROVED,
                        NormalizedDataStatus.INTEGRATED,
                    ],
                ).exclude(
                    imported_row__import_job=session.import_job,
                ).values_list("normalized_data", flat=True)
                if isinstance(data, dict) and data.get(rule.field_name) not in (None, "")
            }

    for row in rows:
        normalized = {}
        issues = []
        severities = []
        violations = []
        if not mappings and not rules:
            issues.append("Aucun mapping ni contrôle métier n'est configuré pour ce type de données.")
            severities.append(RuleSeverity.WARNING)
        for field_name in row.raw_data:
            if field_name not in configured_fields:
                issues.append(f"Le champ « {field_name} » n'est pas configuré pour ce type de données.")
                severities.append(RuleSeverity.WARNING)

        for mapping in mappings:
            value = row.raw_data.get(mapping.source_column)
            if value in (None, ""):
                if mapping.required:
                    issues.append(f"{mapping.source_column} est obligatoire.")
                    severities.append(RuleSeverity.BLOCKING)
                continue
            try:
                normalized[mapping.target_field] = _convert_value(value, mapping.value_type)
            except (ValueError, TypeError):
                issues.append(f"{mapping.source_column} ne respecte pas le type configuré.")
                severities.append(RuleSeverity.ERROR)

        for rule in rules:
            value = normalized.get(rule.field_name, row.raw_data.get(rule.field_name))
            params = rule.parameters or {}
            message = _validate_value(value, rule.rule_type, params)
            if message:
                issues.append(message)
                severities.append(rule.severity)
                violations.append((rule, message, value))
            if rule.rule_type == RuleType.UNIQUE and value not in (None, ""):
                key = (rule.pk, str(value).strip().casefold())
                normalized_value = str(value).strip().casefold()
                if key in seen_unique or normalized_value in existing_unique_values.get(rule.pk, set()):
                    message = f"{rule.field_name} doit être unique."
                    issues.append(message)
                    severities.append(rule.severity)
                    violations.append((rule, message, value))
                seen_unique[key] = row.pk

        if row.pk in duplicate_rows:
            other_rows = ", ".join(str(number) for number in duplicate_rows[row.pk])
            issues.append(f"Doublon potentiel : contenu identique à la/aux ligne(s) {other_rows}.")
            severities.append(RuleSeverity.WARNING)

        if not normalized:
            normalized = dict(row.raw_data)
        rejects_row = any(
            severity in {RuleSeverity.ERROR, RuleSeverity.BLOCKING}
            for severity in severities
        )
        requires_review = bool(issues) and not rejects_row
        row.normalized_data = normalized
        row.validation_message = "; ".join(issues)[:500]
        row.status = (
            ImportRow.RowStatus.REJECTED if rejects_row else
            ImportRow.RowStatus.IN_REVIEW if requires_review else
            ImportRow.RowStatus.VALIDATED
        )
        row.save(update_fields=["normalized_data", "validation_message", "status", "updated_at"])
        if row.imported_row:
            row.imported_row.status = ImportedRowStatus.ERROR if rejects_row else ImportedRowStatus.NEW
            row.imported_row.save(update_fields=["status"])

        validation = Validation.objects.filter(import_job=session.import_job).first()
        if not validation:
            raise ValueError("La validation associée à l'import est introuvable.")
        fingerprint = hashlib.sha256(
            json.dumps(normalized, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        prior_normalized = (
            NormalizedData.objects.filter(imported_row=row.imported_row).order_by("-version").first()
            if row.imported_row else None
        )
        normalized_record = NormalizedData.objects.create(
            imported_row=row.imported_row,
            data_type=session.data_type,
            validation=validation,
            business_key=str(normalized.get("id") or normalized.get("code") or "")[:255] or None,
            normalized_data=normalized,
            data_fingerprint=fingerprint,
            version=(prior_normalized.version + 1) if prior_normalized else 1,
            status=(
                NormalizedDataStatus.INVALID if rejects_row else
                NormalizedDataStatus.NORMALIZED if requires_review else
                NormalizedDataStatus.VALIDATED
            ),
        ) if row.imported_row else None
        if row.imported_row:
            Processing.objects.create(
                import_job=session.import_job,
                imported_row=row.imported_row,
                data_type=session.data_type,
                mode=ProcessingMode.RULES,
                proposed_mapping=normalized,
                status=ProcessingStatus.PROPOSED,
                processed_at=timezone.now(),
            )
        if normalized_record:
            severity_map = {
                RuleSeverity.WARNING: ControlSeverity.WARNING,
                RuleSeverity.ERROR: ControlSeverity.ERROR,
                RuleSeverity.BLOCKING: ControlSeverity.BLOCKING,
            }
            Control.objects.bulk_create([
                Control(
                    normalized_data=normalized_record,
                    validation_rule=rule,
                    field_name=rule.field_name,
                    severity=severity_map[rule.severity],
                    detected_value=str(value)[:1000] if value is not None else None,
                    message=message,
                    corrected=False,
                )
                for rule, message, value in violations
            ])
        if rejects_row:
            error_count += 1
            flagged_count += 1
        elif requires_review:
            review_count += 1
            flagged_count += 1
        else:
            valid_count += 1

    session.status = SessionStatus.IN_REVIEW if error_count or review_count else SessionStatus.VALIDATED
    session.save(update_fields=["status"])
    if session.import_job:
        session.import_job.total_rows = len(rows)
        session.import_job.new_rows = valid_count
        session.import_job.error_rows = error_count
        session.import_job.status = ImportStatus.TO_VALIDATE
        session.import_job.finished_at = timezone.now()
        session.import_job.save(update_fields=[
            "total_rows", "new_rows", "error_rows", "status", "finished_at",
        ])
    return {
        "session_id": session.pk,
        "rows_processed": len(rows),
        "rows_valid": valid_count,
        "rows_in_error": error_count,
        "rows_for_review": review_count,
        "rows_flagged": flagged_count,
        "mappings_applied": len(mappings),
        "rules_applied": len(rules),
        "mode": "REGLES",
    }


def _convert_value(value, value_type):
    from .domain_models import ValueType

    if value_type == ValueType.TEXT:
        return str(value).strip()
    if value_type == ValueType.INTEGER:
        return int(value)
    if value_type == ValueType.DECIMAL:
        return float(str(value).replace(",", "."))
    if value_type == ValueType.BOOLEAN:
        normalized = str(value).strip().lower()
        if normalized in {"1", "true", "oui", "yes"}:
            return True
        if normalized in {"0", "false", "non", "no"}:
            return False
        raise ValueError("booléen invalide")
    if value_type == ValueType.DATE:
        if isinstance(value, datetime):
            return value.date().isoformat()
        return datetime.fromisoformat(str(value)).date().isoformat()
    if value_type == ValueType.JSON:
        import json
        return json.loads(value) if isinstance(value, str) else value
    return value


def _validate_value(value, rule_type, params):
    import re

    from .domain_models import RuleType

    if rule_type == RuleType.REQUIRED and (value is None or str(value).strip() == ""):
        return "Ce champ est obligatoire."
    if value in (None, ""):
        return None
    if rule_type == RuleType.FORMAT and params.get("pattern"):
        if not re.fullmatch(params["pattern"], str(value)):
            return "Le format du champ est invalide."
    elif rule_type == RuleType.RANGE:
        try:
            number = float(value)
        except (ValueError, TypeError):
            return "La valeur doit être numérique."
        if "min" in params and number < float(params["min"]):
            return f"La valeur doit être supérieure ou égale à {params['min']}."
        if "max" in params and number > float(params["max"]):
            return f"La valeur doit être inférieure ou égale à {params['max']}."
    elif rule_type == RuleType.REFERENCE:
        allowed = params.get("values")
        if isinstance(allowed, list) and value not in allowed:
            return "La valeur n'appartient pas au référentiel configuré."
    return None
