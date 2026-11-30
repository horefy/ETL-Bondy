import hashlib
import json
import time
from urllib import error as url_error, parse, request

from django.conf import settings
from dotenv import dotenv_values


class ERPConfigurationError(Exception):
    pass


class ERPDeliveryError(Exception):
    pass


_ERP_SCHEMA_CACHE = None
_ERP_SCHEMA_CACHE_EXPIRES_AT = 0


def validate_erp_configuration():
    return _configuration()


def get_erp_schema(*, force_refresh=False):
    """Read the live, authenticated ERP Prisma schema used by its API."""
    global _ERP_SCHEMA_CACHE, _ERP_SCHEMA_CACHE_EXPIRES_AT
    if not force_refresh and _ERP_SCHEMA_CACHE and time.monotonic() < _ERP_SCHEMA_CACHE_EXPIRES_AT:
        return _ERP_SCHEMA_CACHE
    url, token = _build_erp_url("/api/erp-api/schema", operation="de lecture du schéma")
    probe = request.Request(
        url,
        headers={"X-API-Key": token, "Accept": "application/json"},
        method="GET",
    )
    try:
        with request.urlopen(probe, timeout=10) as response:
            body = json.loads(response.read(10_000_000).decode("utf-8") or "{}")
            if (
                response.status != 200
                or not isinstance(body, dict)
                or body.get("connected") is not True
                or not isinstance(body.get("models"), list)
            ):
                raise ERPDeliveryError("L'ERP n'a pas renvoyé un schéma exploitable.")
            _ERP_SCHEMA_CACHE = body
            _ERP_SCHEMA_CACHE_EXPIRES_AT = time.monotonic() + 60
            return body
    except url_error.HTTPError as error:
        raise ERPDeliveryError(f"Lecture du schéma ERP refusée (HTTP {error.code}).") from error
    except (url_error.URLError, TimeoutError, ValueError) as error:
        raise ERPDeliveryError("Le schéma ERP est injoignable ou illisible.") from error


def check_erp_connection():
    """Probe the authenticated ERP REST health endpoint from the ETL server."""
    try:
        url, token = _build_erp_url("/api/erp-api/health", operation="de vérification")
    except ERPConfigurationError:
        return {"status": "unconfigured", "connected": False}

    probe = request.Request(
        url,
        headers={"X-API-Key": token, "Accept": "application/json"},
        method="GET",
    )
    try:
        with request.urlopen(probe, timeout=4) as response:
            body = json.loads(response.read(8192).decode("utf-8") or "{}")
            if (
                response.status == 200
                and isinstance(body, dict)
                and body.get("service") == "erp"
            ):
                return {"status": "connected", "connected": True}
    except (url_error.HTTPError, url_error.URLError, TimeoutError, ValueError):
        pass
    return {"status": "disconnected", "connected": False}


def _configuration():
    # Django settings are loaded once at process start. Read missing values from
    # the local env file as well so an already-running ETL can pick up the link.
    env_file = dotenv_values(settings.BASE_DIR / ".env")
    base_url = (
        getattr(settings, "ERP_API_BASE_URL", "").strip()
        or (env_file.get("ERP_API_BASE_URL") or "").strip()
    )
    token = (
        getattr(settings, "ERP_API_TOKEN", "").strip()
        or (env_file.get("ERP_API_TOKEN") or "").strip()
    )
    parsed_base = parse.urlsplit(base_url)
    if (
        parsed_base.scheme not in {"http", "https"}
        or (not settings.DEBUG and parsed_base.scheme != "https")
        or not parsed_base.netloc
        or parsed_base.username
        or parsed_base.password
        or parsed_base.query
        or parsed_base.fragment
    ):
        raise ERPConfigurationError(
            "ERP_API_BASE_URL doit être une URL HTTP(S) valide et utiliser HTTPS hors développement."
        )
    if not token:
        raise ERPConfigurationError("ERP_API_TOKEN n'est pas configuré.")
    return base_url.rstrip("/") + "/", token


def make_idempotency_key(session, row):
    reference = session.source_reference or f"session:{session.pk}"
    value = f"{reference}:row:{row.row_number}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _build_erp_url(endpoint, *, operation):
    endpoint = (endpoint or "").strip()
    parsed_endpoint = parse.urlsplit(endpoint)
    if (
        not endpoint
        or parsed_endpoint.scheme
        or parsed_endpoint.netloc
        or parsed_endpoint.query
        or parsed_endpoint.fragment
    ):
        raise ERPConfigurationError(
            f"L'endpoint REST {operation} doit être un chemin relatif configuré dans Django Admin."
        )
    base_url, token = _configuration()
    return base_url + endpoint.lstrip("/"), token


def send_row_to_erp(*, session, row, data_type):
    from .ingestion import erp_form_for_data_type

    erp_form = erp_form_for_data_type(data_type)
    if not erp_form:
        raise ERPConfigurationError(
            f"Aucun formulaire ERP pris en charge n’est associé au type « {data_type.code} ». Configurez-le dans la page Configuration."
        )
    schema = get_erp_schema()
    supported_forms = set(schema.get("supported_forms", []))
    if supported_forms and erp_form not in supported_forms:
        raise ERPConfigurationError(
            f"Le formulaire « {erp_form} » n’est pas pris en charge par l’API REST ERP connectée."
        )
    destinations = schema.get("supported_destinations")
    if isinstance(destinations, list):
        destination = next((
            item for item in destinations
            if item.get("code") == erp_form
            and item.get("department") == data_type.department
            and item.get("actual_table_found") is True
        ), None)
        if not destination:
            raise ERPConfigurationError(
                f"La destination liée au formulaire « {erp_form} » n’existe pas dans la base ERP connectée."
            )
        if data_type.erp_target_table != destination["target_table"]:
            data_type.erp_target_table = destination["target_table"]
            data_type.save(update_fields=["erp_target_table"])
    model = next(
        (
            item for item in schema["models"]
            if str(item.get("table", "")).casefold() == data_type.erp_target_table.casefold()
        ),
        None,
    )
    if not model:
        raise ERPConfigurationError(
            f"La destination ERP « {data_type.erp_target_table} » n'existe plus dans le schéma connecté."
        )
    valid_fields = {
        str(field.get("name", "")).casefold()
        for field in model.get("fields", [])
    }
    actual_table = next(
        (
            table for table in schema.get("database", {}).get("tables", [])
            if str(table.get("name", "")).casefold() == data_type.erp_target_table.casefold()
        ),
        None,
    )
    actual_columns = {
        str(column.get("name", "")).casefold()
        for column in (actual_table or {}).get("columns", [])
    }
    unknown_fields = [
        str(field) for field in (row.normalized_data or row.raw_data)
        if str(field).casefold() not in valid_fields
        or not any(
            str(model_field.get("name", "")).casefold() == str(field).casefold()
            and str(model_field.get("column", "")).casefold() in actual_columns
            for model_field in model.get("fields", [])
        )
    ]
    if unknown_fields:
        raise ERPConfigurationError(
            "Mapping ERP invalide : champ(s) absent(s) de la destination « "
            + data_type.erp_target_table
            + " » : "
            + ", ".join(unknown_fields[:10])
            + "."
        )
    fields_by_name = {
        str(field.get("name", "")).casefold(): field
        for field in model.get("fields", [])
    }
    compatible_types = {
        "int": {"ENTIER"},
        "bigint": {"ENTIER"},
        "float": {"DECIMAL"},
        "decimal": {"DECIMAL"},
        "boolean": {"BOOLEEN"},
        "datetime": {"DATE"},
        "json": {"JSON"},
        "string": {"TEXTE"},
    }
    for mapping in data_type.mappings.filter(active=True):
        field = fields_by_name.get(mapping.target_field.casefold())
        if not field:
            continue
        field_type = "json" if field.get("kind") == "object" or field.get("list") else str(field.get("type", "")).lower()
        allowed = compatible_types.get(field_type)
        if field.get("kind") == "enum":
            allowed = {"TEXTE"}
        if allowed and mapping.value_type not in allowed:
            raise ERPConfigurationError(
                f"Le mapping « {mapping.source_column} → {mapping.target_field} » utilise "
                f"{mapping.value_type}, incompatible avec le type ERP {field.get('type')}."
            )
    # L’ERP expose un point d’entrée unique qui applique ses règles métier par formulaire.
    url, token = _build_erp_url("/api/erp-api/ingest", operation="d’écriture ETL")
    idempotency_key = make_idempotency_key(session, row)
    payload = {
        "idempotency_key": idempotency_key,
        "form": erp_form,
        "target_table": data_type.erp_target_table,
        "technicien": getattr(settings, "ERP_API_TECHNICIAN", "ETL"),
        "source": {
            "session_id": session.pk,
            "file_name": session.file_name,
            "row_number": row.row_number,
        },
        "data": row.normalized_data or row.raw_data,
    }
    outbound = request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"),
        headers={
            "X-API-Key": token,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Idempotency-Key": idempotency_key,
        },
        method="POST",
    )
    try:
        with request.urlopen(outbound, timeout=20) as response:
            response_body = response.read(65536).decode("utf-8")
            try:
                body = json.loads(response_body) if response_body else {}
            except json.JSONDecodeError:
                body = {}
            if not isinstance(body, dict):
                body = {}
            api_status = body.get("status") or {}
            if response.status >= 300 or api_status.get("success") is False:
                details = body.get("payload", {}).get("errors") or body.get("message")
                raise ERPDeliveryError(
                    f"L’ERP a refusé la ligne : {details or 'validation métier en échec.'}"
                )
            erp_data = body.get("data")
            if isinstance(erp_data, list):
                erp_data = erp_data[0] if erp_data else {}
            if not isinstance(erp_data, dict):
                erp_data = {}
            erp_id = (
                body.get("erp_id")
                or body.get("id")
                or body.get("identifier")
                or erp_data.get("erp_id")
                or erp_data.get("id")
                or erp_data.get("identifier")
            )
            return str(erp_id)[:120] if erp_id is not None else "", idempotency_key
    except ERPDeliveryError:
        raise
    except url_error.HTTPError as error:
        raise ERPDeliveryError(f"L'ERP a refusé la ligne (HTTP {error.code}).") from error
    except (url_error.URLError, TimeoutError) as error:
        raise ERPDeliveryError("L'ERP est injoignable ou le délai de réponse a expiré.") from error


def deliver_validated_rows(sessions):
    from .ingestion import erp_form_for_data_type
    from .models import ImportRow, IntegrationLog, SessionStatus

    sent = 0
    errors = 0
    rows_processed = 0
    warnings = []
    for session in sessions:
        if session.excluded_from_erp:
            continue
        rows = session.rows.filter(
            status=ImportRow.RowStatus.VALIDATED,
        ).order_by("row_number")
        for row in rows:
            rows_processed += 1
            try:
                if not session.data_type:
                    raise ERPConfigurationError(
                        "Aucun type de données ERP n'est associé à cette session."
                    )
                if not session.data_type.mappings.filter(active=True).exists():
                    raise ERPConfigurationError(
                        f"Aucun mapping actif pour « {session.data_type.name} ». "
                        "Configurez les colonnes source et les champs ERP avant l’intégration."
                    )
                if not erp_form_for_data_type(session.data_type):
                    raise ERPConfigurationError(
                        f"Aucun formulaire ERP n’est associé à « {session.data_type.name} ». "
                        "Configurez la destination dans la page Configuration."
                    )
                erp_id, _ = send_row_to_erp(
                    session=session,
                    row=row,
                    data_type=session.data_type,
                )
            except (ERPConfigurationError, ERPDeliveryError) as error:
                errors += 1
                warnings.append(f"{session.file_name}, ligne {row.row_number} : {error}")
                IntegrationLog.objects.create(
                    session=session,
                    row=row,
                    department=session.department,
                    target_table=session.data_type.erp_target_table if session.data_type else "",
                    status=IntegrationLog.LogStatus.ERROR,
                    message=str(error)[:500],
                )
                continue

            IntegrationLog.objects.create(
                session=session,
                row=row,
                department=session.department,
                target_table=session.data_type.erp_target_table,
                status=IntegrationLog.LogStatus.OK,
                erp_id=erp_id,
                message="Donnée transmise à l'ERP.",
            )
            row.status = ImportRow.RowStatus.INTEGRATED
            row.save(update_fields=["status", "updated_at"])
            sent += 1

        if (
            session.rows.exists()
            and not session.rows.exclude(status=ImportRow.RowStatus.INTEGRATED).exists()
        ):
            session.status = SessionStatus.INTEGRATED
            session.save(update_fields=["status"])

    return {
        "rows_processed": rows_processed,
        "sent": sent,
        "errors": errors,
        "warnings": warnings,
    }
