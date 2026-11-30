"""Django models for the data-ingestion schema."""

import uuid

from django.db import models


class Char36UUIDField(models.UUIDField):
    def db_type(self, connection):
        return "char(36)"

    def get_db_prep_value(self, value, connection, prepared=False):
        value = self.to_python(value)
        return str(value) if value is not None else None


class AuthType(models.TextChoices):
    OAUTH = "OAUTH", "OAuth"
    SERVICE_ACCOUNT = "COMPTE_SERVICE", "Compte de service"


class GoogleAccountStatus(models.TextChoices):
    ACTIVE = "ACTIF", "Actif"
    EXPIRED = "EXPIRE", "Expiré"
    REVOKED = "REVOQUE", "Révoqué"


class GoogleSourceType(models.TextChoices):
    DRIVE_FOLDER = "DOSSIER_DRIVE", "Dossier Drive"
    DRIVE_FILE = "FICHIER_DRIVE", "Fichier Drive"
    GOOGLE_SHEET = "GOOGLE_SHEET", "Google Sheet"
    GMAIL_QUERY = "RECHERCHE_GMAIL", "Recherche Gmail"
    GMAIL_ATTACHMENT = "PIECE_JOINTE_GMAIL", "Pièce jointe Gmail"


class Department(models.TextChoices):
    GREEN = "GREEN", "Green"
    BLUE = "BLUE", "Blue"


class SourceTriggerMode(models.TextChoices):
    SCHEDULED = "PLANIFIE", "Planifié"
    WEBHOOK = "WEBHOOK", "Webhook"


class SyncTrigger(models.TextChoices):
    SCHEDULED = "PLANIFIE", "Planifié"
    WEBHOOK = "WEBHOOK", "Webhook"
    RESUME = "REPRISE", "Reprise"


class SyncStatus(models.TextChoices):
    NO_CHANGE = "AUCUN_CHANGEMENT", "Aucun changement"
    IMPORT_CREATED = "IMPORT_CREE", "Import créé"
    ERROR = "ERREUR", "Erreur"


class ImportStatus(models.TextChoices):
    RECEIVED = "RECU", "Reçu"
    PROCESSING = "EN_COURS", "En cours"
    TO_VALIDATE = "A_VALIDER", "À valider"
    APPROVED = "APPROUVE", "Approuvé"
    REJECTED = "REJETE", "Rejeté"
    COMPLETED = "TERMINE", "Terminé"
    ERROR = "ERREUR", "Erreur"


class ImportedRowStatus(models.TextChoices):
    NEW = "NOUVELLE", "Nouvelle"
    MODIFIED = "MODIFIEE", "Modifiée"
    UNCHANGED = "INCHANGEE", "Inchangée"
    ERROR = "ERREUR", "Erreur"
    IGNORED = "IGNOREE", "Ignorée"


class ValueType(models.TextChoices):
    TEXT = "TEXTE", "Texte"
    INTEGER = "ENTIER", "Entier"
    DECIMAL = "DECIMAL", "Décimal"
    DATE = "DATE", "Date"
    BOOLEAN = "BOOLEEN", "Booléen"
    GPS = "GPS", "GPS"
    JSON = "JSON", "JSON"


class RuleType(models.TextChoices):
    REQUIRED = "OBLIGATOIRE", "Obligatoire"
    FORMAT = "FORMAT", "Format"
    RANGE = "PLAGE", "Plage"
    REFERENCE = "REFERENTIEL", "Référentiel"
    UNIQUE = "UNICITE", "Unicité"


class RuleSeverity(models.TextChoices):
    WARNING = "AVERTISSEMENT", "Avertissement"
    ERROR = "ERREUR", "Erreur"
    BLOCKING = "BLOQUANT", "Bloquant"


class ProcessingMode(models.TextChoices):
    RULES = "REGLES", "Règles"
    AI = "IA", "IA"
    HYBRID = "HYBRIDE", "Hybride"
    MANUAL = "MANUEL", "Manuel"


class ProcessingStatus(models.TextChoices):
    PROPOSED = "PROPOSE", "Proposé"
    ACCEPTED = "ACCEPTE", "Accepté"
    TO_CORRECT = "A_CORRIGER", "À corriger"
    REJECTED = "REJETE", "Rejeté"


class NormalizedDataStatus(models.TextChoices):
    NORMALIZED = "NORMALISEE", "Normalisée"
    INVALID = "INVALIDE", "Invalide"
    VALIDATED = "VALIDEE", "Validée"
    APPROVED = "APPROUVEE", "Approuvée"
    INTEGRATED = "INTEGREE", "Intégrée"


class ControlSeverity(models.TextChoices):
    INFO = "INFO", "Information"
    WARNING = "AVERTISSEMENT", "Avertissement"
    ERROR = "ERREUR", "Erreur"
    BLOCKING = "BLOQUANT", "Bloquant"


class UserRole(models.TextChoices):
    ADMIN = "ADMIN", "Administrateur"
    VALIDATOR = "VALIDATEUR", "Validateur"
    OPERATOR = "OPERATEUR", "Opérateur"
    READER = "LECTEUR", "Lecteur"


class ValidationStatus(models.TextChoices):
    PENDING = "EN_ATTENTE", "En attente"
    APPROVED = "APPROUVE", "Approuvé"
    REJECTED = "REJETE", "Rejeté"
    PARTIALLY_APPROVED = "PARTIELLEMENT_APPROUVE", "Partiellement approuvé"


class ErpOperation(models.TextChoices):
    CREATE = "CREER", "Créer"
    UPDATE = "MODIFIER", "Modifier"
    ADD = "AJOUTER", "Ajouter"
    ARCHIVE = "ARCHIVER", "Archiver"


class ErpSendStatus(models.TextChoices):
    READY = "PRET", "Prêt"
    PROCESSING = "EN_COURS", "En cours"
    SENT = "ENVOYE", "Envoyé"
    RETRY = "REESSAI", "Nouvel essai"
    ERROR = "ERREUR", "Erreur"


class ErpResponseStatus(models.TextChoices):
    CREATED = "CREEE", "Créée"
    UPDATED = "MODIFIEE", "Modifiée"
    DUPLICATE = "DOUBLON", "Doublon"
    REJECTED = "REJETEE", "Rejetée"
    ERROR = "ERREUR", "Erreur"


def enum_constraint(field, values, name):
    return models.CheckConstraint(
        condition=models.Q(**{f"{field}__in": [value for value, _ in values.choices]}),
        name=name,
    )


class GoogleAccount(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    gmail_email = models.EmailField(max_length=255, unique=True)
    google_user_id = models.CharField(max_length=255, unique=True)
    auth_type = models.CharField(max_length=30, choices=AuthType.choices, db_column="type_auth")
    encrypted_access_token = models.TextField(null=True, blank=True, db_column="access_token_chiffre")
    encrypted_refresh_token = models.TextField(null=True, blank=True, db_column="refresh_token_chiffre")
    token_expires_at = models.DateTimeField(null=True, blank=True, db_column="token_expire_at")
    status = models.CharField(max_length=30, choices=GoogleAccountStatus.choices, db_column="statut")

    class Meta:
        db_table = "compte_google"
        constraints = [enum_constraint("auth_type", AuthType, "ck_compte_google_auth_type"), enum_constraint("status", GoogleAccountStatus, "ck_compte_google_statut")]


class GoogleSource(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    google_account = models.ForeignKey(GoogleAccount, db_column="compte_google_id", on_delete=models.DO_NOTHING, related_name="sources")
    source_type = models.CharField(max_length=30, choices=GoogleSourceType.choices, db_column="type_source")
    google_file_id = models.CharField(max_length=255, unique=True)
    source_name = models.CharField(max_length=255, db_column="nom_source")
    department = models.CharField(max_length=20, choices=Department.choices, db_column="departement")
    trigger_mode = models.CharField(max_length=30, choices=SourceTriggerMode.choices, db_column="mode_declenchement")
    frequency_minutes = models.PositiveIntegerField(null=True, blank=True, db_column="frequence_minutes")
    last_revision = models.CharField(max_length=255, null=True, blank=True, db_column="derniere_revision")
    last_seen_modified_at = models.DateTimeField(null=True, blank=True, db_column="derniere_modification_vue")
    last_synced_at = models.DateTimeField(null=True, blank=True)
    watch_channel_id = models.CharField(max_length=255, null=True, blank=True)
    watch_expires_at = models.DateTimeField(null=True, blank=True, db_column="watch_expire_at")
    active = models.BooleanField(default=True, db_column="actif")

    class Meta:
        db_table = "source_google"
        constraints = [
            enum_constraint("source_type", GoogleSourceType, "ck_source_google_type"),
            enum_constraint("department", Department, "ck_source_google_departement"),
            enum_constraint("trigger_mode", SourceTriggerMode, "ck_source_google_declenchement"),
        ]


class DataType(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=100, unique=True)
    name = models.CharField(max_length=255, db_column="nom")
    department = models.CharField(max_length=20, choices=Department.choices, db_column="departement")
    erp_target_table = models.CharField(max_length=255, db_column="table_erp_cible")
    erp_endpoint = models.CharField(max_length=500, db_column="endpoint_erp")
    erp_read_endpoint = models.CharField(
        max_length=500,
        db_column="endpoint_erp_lecture",
        default="",
        blank=True,
    )
    integration_order = models.PositiveIntegerField(default=0, db_column="ordre_integration")
    active = models.BooleanField(default=True, db_column="actif")

    class Meta:
        db_table = "type_donnee"
        constraints = [enum_constraint("department", Department, "ck_type_donnee_departement")]


class SourceTab(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    google_source = models.ForeignKey(GoogleSource, db_column="source_google_id", on_delete=models.DO_NOTHING, related_name="tabs")
    data_type = models.ForeignKey(DataType, db_column="type_donnee_id", on_delete=models.DO_NOTHING, related_name="tabs")
    tab_name = models.CharField(max_length=255, db_column="nom_onglet")
    header_row = models.PositiveIntegerField(db_column="ligne_entete")
    active = models.BooleanField(db_column="actif")

    class Meta:
        db_table = "onglet_source"


class Synchronization(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    google_source = models.ForeignKey(GoogleSource, db_column="source_google_id", on_delete=models.DO_NOTHING, related_name="synchronizations")
    trigger = models.CharField(max_length=30, choices=SyncTrigger.choices, db_column="declencheur")
    started_at = models.DateTimeField(db_column="date_debut")
    finished_at = models.DateTimeField(null=True, blank=True, db_column="date_fin")
    status = models.CharField(max_length=30, choices=SyncStatus.choices, db_column="statut")
    error_message = models.TextField(null=True, blank=True, db_column="message_erreur")

    class Meta:
        db_table = "synchronisation"
        constraints = [
            enum_constraint("trigger", SyncTrigger, "ck_synchronisation_declencheur"),
            enum_constraint("status", SyncStatus, "ck_synchronisation_statut"),
        ]


class ImportJob(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    synchronization = models.OneToOneField(Synchronization, db_column="synchronisation_id", on_delete=models.DO_NOTHING, related_name="import_job")
    google_source = models.ForeignKey(GoogleSource, db_column="source_google_id", on_delete=models.DO_NOTHING, related_name="imports")
    code = models.CharField(max_length=100, unique=True, db_column="code_import")
    google_revision = models.CharField(max_length=255, null=True, blank=True, db_column="revision_google")
    started_at = models.DateTimeField(db_column="date_debut")
    finished_at = models.DateTimeField(null=True, blank=True, db_column="date_fin")
    status = models.CharField(max_length=30, choices=ImportStatus.choices, db_column="statut")
    total_rows = models.PositiveIntegerField(db_column="lignes_total")
    new_rows = models.PositiveIntegerField(db_column="lignes_nouvelles")
    modified_rows = models.PositiveIntegerField(db_column="lignes_modifiees")
    error_rows = models.PositiveIntegerField(db_column="lignes_erreur")

    class Meta:
        db_table = "import"
        constraints = [enum_constraint("status", ImportStatus, "ck_import_statut")]


class ImportedRow(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    import_job = models.ForeignKey(ImportJob, db_column="import_id", on_delete=models.DO_NOTHING, related_name="rows")
    source_tab = models.ForeignKey(SourceTab, db_column="onglet_source_id", on_delete=models.DO_NOTHING, related_name="rows")
    row_number = models.PositiveIntegerField(db_column="numero_ligne")
    original_values = models.JSONField(db_column="valeurs_originales")
    row_fingerprint = models.CharField(max_length=64, db_column="empreinte_ligne")
    status = models.CharField(max_length=30, choices=ImportedRowStatus.choices, db_column="statut")

    class Meta:
        db_table = "ligne_import"
        constraints = [enum_constraint("status", ImportedRowStatus, "ck_ligne_import_statut")]


class FieldMapping(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    data_type = models.ForeignKey(DataType, db_column="type_donnee_id", on_delete=models.DO_NOTHING, related_name="mappings")
    source_column = models.CharField(max_length=255, db_column="colonne_source")
    target_field = models.CharField(max_length=255, db_column="champ_cible")
    value_type = models.CharField(max_length=30, choices=ValueType.choices, db_column="type_valeur")
    required = models.BooleanField(db_column="obligatoire")
    transformation = models.CharField(max_length=500, null=True, blank=True)
    version = models.PositiveIntegerField()
    active = models.BooleanField(db_column="actif")

    class Meta:
        db_table = "mapping_champ"
        constraints = [enum_constraint("value_type", ValueType, "ck_mapping_champ_type_valeur")]


class ValidationRule(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    data_type = models.ForeignKey(DataType, db_column="type_donnee_id", on_delete=models.DO_NOTHING, related_name="rules")
    field_name = models.CharField(max_length=255, db_column="champ_concerne")
    rule_type = models.CharField(max_length=30, choices=RuleType.choices, db_column="type_regle")
    parameters = models.JSONField(null=True, blank=True, db_column="parametre")
    severity = models.CharField(max_length=30, choices=RuleSeverity.choices, db_column="gravite")
    version = models.PositiveIntegerField()
    active = models.BooleanField(db_column="actif")

    class Meta:
        db_table = "regle_controle"
        constraints = [
            enum_constraint("rule_type", RuleType, "ck_regle_controle_type"),
            enum_constraint("severity", RuleSeverity, "ck_regle_controle_gravite"),
        ]


class Processing(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    import_job = models.ForeignKey(ImportJob, db_column="import_id", on_delete=models.DO_NOTHING, related_name="processings")
    imported_row = models.ForeignKey(ImportedRow, db_column="ligne_import_id", on_delete=models.DO_NOTHING, related_name="processings")
    data_type = models.ForeignKey(DataType, db_column="type_donnee_id", on_delete=models.DO_NOTHING, related_name="processings")
    mode = models.CharField(max_length=30, choices=ProcessingMode.choices)
    confidence_score = models.DecimalField(max_digits=5, decimal_places=4, null=True, blank=True, db_column="score_confiance")
    proposed_mapping = models.JSONField(null=True, blank=True, db_column="mapping_propose")
    ai_model = models.CharField(max_length=255, null=True, blank=True, db_column="modele_ia")
    status = models.CharField(max_length=30, choices=ProcessingStatus.choices, db_column="statut")
    processed_at = models.DateTimeField(db_column="date_traitement")

    class Meta:
        db_table = "traitement"
        constraints = [
            enum_constraint("mode", ProcessingMode, "ck_traitement_mode"),
            enum_constraint("status", ProcessingStatus, "ck_traitement_statut"),
        ]


class NormalizedData(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    imported_row = models.ForeignKey(ImportedRow, db_column="ligne_import_id", on_delete=models.DO_NOTHING, related_name="normalized_data")
    data_type = models.ForeignKey(DataType, db_column="type_donnee_id", on_delete=models.DO_NOTHING, related_name="normalized_data")
    validation = models.ForeignKey("Validation", db_column="validation_id", on_delete=models.DO_NOTHING, related_name="normalized_data")
    business_key = models.CharField(max_length=255, null=True, blank=True, db_column="cle_metier")
    normalized_data = models.JSONField(db_column="donnees_normalisees")
    data_fingerprint = models.CharField(max_length=64, db_column="empreinte_donnee")
    version = models.PositiveIntegerField()
    status = models.CharField(max_length=30, choices=NormalizedDataStatus.choices, db_column="statut")

    class Meta:
        db_table = "donnee_normalisee"
        constraints = [enum_constraint("status", NormalizedDataStatus, "ck_donnee_normalisee_statut")]


class Control(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    normalized_data = models.ForeignKey(NormalizedData, db_column="donnee_normalisee_id", on_delete=models.DO_NOTHING, related_name="controls")
    validation_rule = models.ForeignKey(ValidationRule, db_column="regle_controle_id", on_delete=models.DO_NOTHING, related_name="controls")
    reference_data = models.ForeignKey(NormalizedData, db_column="donnee_reference_id", on_delete=models.DO_NOTHING, null=True, blank=True, related_name="referencing_controls")
    field_name = models.CharField(max_length=255, null=True, blank=True, db_column="champ_concerne")
    severity = models.CharField(max_length=30, choices=ControlSeverity.choices, db_column="gravite")
    detected_value = models.TextField(null=True, blank=True, db_column="valeur_detectee")
    message = models.TextField()
    corrected = models.BooleanField(db_column="corrige")

    class Meta:
        db_table = "controle"
        constraints = [enum_constraint("severity", ControlSeverity, "ck_controle_gravite")]


class PortalUser(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    last_name = models.CharField(max_length=150, db_column="nom")
    email = models.EmailField(max_length=255, unique=True)
    role = models.CharField(max_length=30, choices=UserRole.choices)

    class Meta:
        db_table = "utilisateur"
        constraints = [enum_constraint("role", UserRole, "ck_utilisateur_role")]


class Validation(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    import_job = models.ForeignKey(ImportJob, db_column="import_id", on_delete=models.DO_NOTHING, related_name="validations")
    validated_by = models.ForeignKey(PortalUser, db_column="valide_par", on_delete=models.DO_NOTHING, related_name="validations")
    status = models.CharField(max_length=40, choices=ValidationStatus.choices, db_column="statut")
    validated_at = models.DateTimeField(null=True, blank=True, db_column="date_validation")
    comment = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "validation"
        constraints = [enum_constraint("status", ValidationStatus, "ck_validation_statut")]


class ErpSend(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    normalized_data = models.ForeignKey(NormalizedData, db_column="donnee_normalisee_id", on_delete=models.DO_NOTHING, related_name="erp_sends")
    data_type = models.ForeignKey(DataType, db_column="type_donnee_id", on_delete=models.DO_NOTHING, related_name="erp_sends")
    target_table = models.CharField(max_length=255, db_column="table_erp_cible")
    operation = models.CharField(max_length=30, choices=ErpOperation.choices)
    idempotency_key = models.CharField(max_length=255, unique=True, db_column="cle_idempotence")
    message = models.JSONField(db_column="message_json")
    status = models.CharField(max_length=30, choices=ErpSendStatus.choices, db_column="statut")
    attempts = models.PositiveIntegerField(db_column="tentatives")
    sent_at = models.DateTimeField(null=True, blank=True, db_column="date_envoi")

    class Meta:
        db_table = "envoi_erp"
        constraints = [
            enum_constraint("operation", ErpOperation, "ck_envoi_erp_operation"),
            enum_constraint("status", ErpSendStatus, "ck_envoi_erp_statut"),
        ]


class ErpResponse(models.Model):
    id = Char36UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    erp_send = models.ForeignKey(ErpSend, db_column="envoi_erp_id", on_delete=models.DO_NOTHING, related_name="responses")
    http_code = models.PositiveSmallIntegerField(null=True, blank=True, db_column="code_http")
    status = models.CharField(max_length=30, choices=ErpResponseStatus.choices, db_column="statut")
    erp_identifier = models.CharField(max_length=255, null=True, blank=True, db_column="identifiant_erp")
    erp_code = models.CharField(max_length=100, null=True, blank=True, db_column="code_erp")
    error_message = models.TextField(null=True, blank=True, db_column="message_erreur")
    responded_at = models.DateTimeField(db_column="date_reponse")

    class Meta:
        db_table = "reponse_erp"
        constraints = [enum_constraint("status", ErpResponseStatus, "ck_reponse_erp_statut")]
