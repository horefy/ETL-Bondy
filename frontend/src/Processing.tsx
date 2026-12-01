import { Fragment, useCallback, useEffect, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  Activity,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  CloudDownload,
  Database,
  Download,
  ExternalLink,
  Filter,
  FileDown,
  LoaderCircle,
  Play,
  RefreshCw,
  Search,
  Sparkles,
  X,
} from "lucide-react";
import { api, API_BASE, dateLabel, Status } from "./App";
import "./processing.css";

type PortalUser = {
  authenticated: boolean;
  email?: string;
  name?: string;
  role?: string;
  csrf_token?: string;
};

type DataTypeOption = {
  id: string;
  code: string;
  name: string;
  department: "BLUE" | "GREEN";
  is_generic?: boolean;
};

type DiscoveryFile = {
  id: string;
  name: string;
  kind: "FICHIER_DRIVE" | "GOOGLE_SHEET" | "PIECE_JOINTE_GMAIL";
  location: string;
  modified_at: string | null;
  imported: boolean;
};

type DiscoveryResponse = {
  files: DiscoveryFile[];
  warnings: string[];
};
type DriveFileSelection = Pick<DiscoveryFile, "id" | "name" | "kind">;

type ProcessingSession = {
  id: number;
  file_name: string;
  department: "MANGROVE" | "REFORESTATION";
  status: string;
  idempotency_reference?: string;
  total_rows: number;
  validated_rows: number;
  error_rows: number;
  review_rows: number;
  created_at: string;
  google_url?: string | null;
};

type ProcessingRow = {
  id: number;
  row_number: number;
  raw_data: Record<string, unknown>;
  normalized_data: Record<string, unknown>;
  status: string;
  validation_message: string;
  anomaly_columns?: string[];
};

type ProcessingResult = {
  rows_processed?: number;
  rows_valid?: number;
  rows_in_error?: number;
  rows_for_review?: number;
  rows_scanned?: number;
  sheets_scanned?: number;
  session_ids?: number[];
  rows_flagged?: number;
  rules_applied?: number;
  mappings_applied?: number;
  detail?: string;
};

type AutoSyncResult = {
  files_scanned: number;
  sessions_created: number;
  rows_processed: number;
  rows_cleaned: number;
  rows_flagged?: number;
  rows_in_error?: number;
  rows_for_review?: number;
  errors: number;
  outcome: string;
  warnings: string[];
  detail: string;
  execution_report?: ExecutionReport;
};

type ExecutionReportSummary = {
  execution_type: string;
  files_selected: number;
  files_scanned: number;
  sessions_created: number;
  rows_processed: number;
  rows_cleaned: number;
  rows_flagged: number;
  rows_in_error: number;
  rows_for_review: number;
  unclassified_files: number;
  errors: number;
  erp_status: string;
  duration_seconds: number;
};

type ExecutionReport = {
  id: string;
  department: WorkspaceDepartment;
  status: string;
  started_at: string;
  completed_at: string;
  summary: ExecutionReportSummary;
  source_files: DriveFileSelection[];
  warnings: string[];
  details?: {
    session_id: number;
    file_name: string;
    review_dismissed?: boolean;
    status: string;
    idempotency_reference?: string;
    total_rows: number;
    validated_rows: number;
    error_rows: number;
    review_rows: number;
    erp_references: string[];
    anomalies: {
      row_number: number;
      status: string;
      message: string;
      columns: string[];
      raw_data: Record<string, unknown>;
      normalized_data: Record<string, unknown>;
      erp_references: string[];
    }[];
  }[];
};

type AccountStatus = "loading" | "linked" | "missing" | "error";
type WorkspaceDepartment = "BLUE" | "GREEN";

const fileKey = (file: DiscoveryFile) => `${file.kind}:${file.id}`;

function modifiedLabel(value: string | null) {
  if (!value) return "—";
  const timestamp = /^\d+$/.test(value) ? Number(value) : Date.parse(value);
  if (!Number.isFinite(timestamp)) return "—";
  return new Date(timestamp).toLocaleDateString("fr-FR");
}

async function downloadExecutionFile(url: string, fileName: string) {
  const response = await fetch(`${API_BASE}${url}`, { credentials: "include" });
  if (!response.ok) {
    const body = await response.json().catch(() => ({})) as { detail?: string };
    throw new Error(body.detail ?? `Téléchargement impossible (${response.status}).`);
  }
  const blob = await response.blob();
  const objectUrl = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = objectUrl;
  link.download = fileName;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}

function ProcessingDialog({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onClose]);

  return (
    <div className="processing-dialog-backdrop" onMouseDown={onClose}>
      <section
        className="processing-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <header className="processing-dialog-header">
          <h2>{title}</h2>
          <button className="icon-button" aria-label="Fermer" onClick={onClose}><X size={18} /></button>
        </header>
        <div className="processing-dialog-content">{children}</div>
      </section>
    </div>
  );
}

export function Processing({
  user,
  selectedFiles,
  analysisSelection,
  onAnalysisSelectionChange,
  workspaceDepartment,
  onOpenIntegration,
}: {
  user: PortalUser | null;
  selectedFiles: DriveFileSelection[] | null;
  analysisSelection: DriveFileSelection[];
  onAnalysisSelectionChange: (files: DriveFileSelection[]) => void;
  workspaceDepartment: WorkspaceDepartment;
  onOpenIntegration: () => void;
}) {
  const [files, setFiles] = useState<DiscoveryFile[]>([]);
  const [dataTypes, setDataTypes] = useState<DataTypeOption[]>([]);
  const [selectedTypes, setSelectedTypes] = useState<Record<string, string>>({});
  const [accountEmail, setAccountEmail] = useState("");
  const [accountStatus, setAccountStatus] = useState<AccountStatus>("loading");
  const [sessions, setSessions] = useState<ProcessingSession[]>([]);
  const [executionReports, setExecutionReports] = useState<ExecutionReport[]>([]);
  const [expandedReport, setExpandedReport] = useState<string | null>(null);
  const [reportDetails, setReportDetails] = useState<Record<string, ExecutionReport>>({});
  const [loadingReport, setLoadingReport] = useState<string | null>(null);
  const [anomalyRows, setAnomalyRows] = useState<Record<number, ProcessingRow[]>>({});
  const [loadingAnomalies, setLoadingAnomalies] = useState<number | null>(null);
  const [expandedAnomalies, setExpandedAnomalies] = useState<number | null>(null);
  const [showFileFilters, setShowFileFilters] = useState(false);
  const [showWarnings, setShowWarnings] = useState(false);
  const [scanning, setScanning] = useState(true);
  const [activeFile, setActiveFile] = useState("");
  const [activeSession, setActiveSession] = useState<number | null>(null);
  const [autoSyncBusy, setAutoSyncBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [warnings, setWarnings] = useState<string[]>([]);
  const [filesPage, setFilesPage] = useState(0);
  const [filesPerPage, setFilesPerPage] = useState(10);
  const [fileSearch, setFileSearch] = useState("");
  const [fileKindFilter, setFileKindFilter] = useState("all");
  const [fileImportFilter, setFileImportFilter] = useState("all");
  const [fileSelectionFilter, setFileSelectionFilter] = useState("all");

  const departmentTypes = dataTypes.filter((type) => type.department === workspaceDepartment);
  const departmentLabel = workspaceDepartment === "BLUE" ? "Bleue · Mangrove" : "Green · Reboisement";
  const activeFileFilterCount = [fileKindFilter !== "all", fileImportFilter !== "all", fileSelectionFilter !== "all"]
    .filter(Boolean).length;

  const load = useCallback(async () => {
    setScanning(true);
    setError("");
    setWarnings([]);
    let loadedDataTypes: DataTypeOption[] = [];
    let loadedAccountStatus: AccountStatus = "error";
    const [sourceResult, discoveryResult, historyResult, reportResult] = await Promise.allSettled([
      api<{ account_email?: string; data_types?: DataTypeOption[] }>(
        `/api/google/sources/?department=${workspaceDepartment}`,
      ),
      api<DiscoveryResponse>("/api/google/discoveries/"),
      api<{ history: ProcessingSession[] }>(
        `/api/processing/history/?limit=100&department=${workspaceDepartment}`,
      ),
      api<{ reports: ExecutionReport[] }>(
        `/api/processing/reports/?limit=20&department=${workspaceDepartment}`,
      ),
    ]);
    setExecutionReports(reportResult.status === "fulfilled" ? reportResult.value.reports ?? [] : []);

    if (sourceResult.status === "fulfilled") {
      const sourceData = sourceResult.value;
      const linkedEmail = sourceData.account_email ?? "";
      loadedDataTypes = sourceData.data_types ?? [];
      loadedAccountStatus = linkedEmail ? "linked" : "missing";
      setAccountEmail(linkedEmail);
      setAccountStatus(loadedAccountStatus);
      setDataTypes(loadedDataTypes);
    } else {
      setAccountEmail("");
      setDataTypes([]);
      setAccountStatus("error");
    }

    if (discoveryResult.status === "rejected") {
      setError(
        discoveryResult.reason instanceof Error
          ? discoveryResult.reason.message
          : "Impossible de charger les fichiers du compte Google.",
      );
      setWarnings([
        ...(loadedAccountStatus === "error" ? ["L’état de liaison du compte Google n’a pas pu être vérifié."] : []),
        ...(historyResult.status === "rejected" ? ["L'historique des imports n'a pas pu être chargé."] : []),
        ...(reportResult.status === "rejected" ? ["Les rapports d'exécution n'ont pas pu être chargés."] : []),
      ]);
      setSessions(historyResult.status === "fulfilled" ? historyResult.value.history ?? [] : []);
      setScanning(false);
      return;
    }

    const discoveryData = discoveryResult.value;
    const selectedKeys = selectedFiles
      ? new Set(selectedFiles.map((file) => `${file.kind}:${file.id}`))
      : null;
    const nextFiles = (discoveryData.files ?? []).filter(
      (file) => !selectedKeys || selectedKeys.has(fileKey(file)),
    );
    setFiles(nextFiles);
    setWarnings([
      ...(loadedAccountStatus === "error" ? ["L’état de liaison du compte Google n’a pas pu être vérifié."] : []),
      ...(discoveryData.warnings ?? []),
      ...(historyResult.status === "rejected" ? ["L'historique des imports n'a pas pu être chargé."] : []),
      ...(reportResult.status === "rejected" ? ["Les rapports d'exécution n'ont pas pu être chargés."] : []),
    ]);
    setSessions(historyResult.status === "fulfilled" ? historyResult.value.history ?? [] : []);
    const availableTypeIds = new Set(
      loadedDataTypes
        .filter((type) => type.department === workspaceDepartment)
        .map((type) => type.id),
    );
    const firstDepartmentType = loadedDataTypes.find((type) => type.department === workspaceDepartment);
    setSelectedTypes((current) => {
      const next = { ...current };
      for (const file of nextFiles) {
        if ((!next[fileKey(file)] || !availableTypeIds.has(next[fileKey(file)])) && firstDepartmentType) {
          next[fileKey(file)] = firstDepartmentType.id;
        }
      }
      return next;
    });
    setScanning(false);
  }, [selectedFiles, workspaceDepartment]);

  useEffect(() => { void load(); }, [load]);

  const selectedAnalysisKeys = new Set(analysisSelection.map((file) => `${file.kind}:${file.id}`));
  const selectedAnalysisFiles = files.filter((file) => selectedAnalysisKeys.has(fileKey(file)));
  const normalizedFileSearch = fileSearch.trim().toLocaleLowerCase("fr");
  const filteredFiles = files.filter((file) => {
    const matchesSearch = !normalizedFileSearch
      || file.name.toLocaleLowerCase("fr").includes(normalizedFileSearch)
      || file.location.toLocaleLowerCase("fr").includes(normalizedFileSearch);
    const matchesKind = fileKindFilter === "all" || file.kind === fileKindFilter;
    const matchesImport = fileImportFilter === "all"
      || (fileImportFilter === "imported" ? file.imported : !file.imported);
    const matchesSelection = fileSelectionFilter === "all"
      || (fileSelectionFilter === "selected"
        ? selectedAnalysisKeys.has(fileKey(file))
        : !selectedAnalysisKeys.has(fileKey(file)));
    return matchesSearch && matchesKind && matchesImport && matchesSelection;
  });
  const filesPageCount = Math.ceil(filteredFiles.length / filesPerPage);
  const currentFilesPage = Math.min(filesPage, Math.max(0, filesPageCount - 1));
  const visibleFiles = filteredFiles.slice(
    currentFilesPage * filesPerPage,
    (currentFilesPage + 1) * filesPerPage,
  );
  const firstVisibleFile = filteredFiles.length ? currentFilesPage * filesPerPage + 1 : 0;
  const lastVisibleFile = Math.min((currentFilesPage + 1) * filesPerPage, filteredFiles.length);

  useEffect(() => { setFilesPage(0); }, [fileSearch, fileKindFilter, fileImportFilter, fileSelectionFilter]);

  const toggleAnalysisFile = (file: DiscoveryFile, checked: boolean) => {
    const next = new Set(selectedAnalysisKeys);
    if (checked) next.add(fileKey(file));
    else next.delete(fileKey(file));
    onAnalysisSelectionChange(
      files
        .filter((candidate) => next.has(fileKey(candidate)))
        .map(({ id, name, kind }) => ({ id, name, kind })),
    );
  };

  const importFile = async (file: DiscoveryFile) => {
    const typeId = selectedTypes[fileKey(file)];
    if (!typeId) {
      setError("Choisissez le type de données avant l'importation.");
      return;
    }
    setActiveFile(fileKey(file));
    setNotice("");
    setError("");
    try {
      const result = await api<ProcessingResult>("/api/google/discoveries/", {
        method: "POST",
        body: JSON.stringify({ file_id: file.id, kind: file.kind, data_type_id: typeId }),
      }, user?.csrf_token);
      setNotice(result.detail ?? "Import terminé.");
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "L'importation du fichier a échoué.");
    } finally {
      setActiveFile("");
    }
  };

  const autoSync = async () => {
    setAutoSyncBusy(true);
    setNotice("");
    setError("");
    setWarnings([]);
    try {
      const result = await api<AutoSyncResult>("/api/google/auto-sync/", {
        method: "POST",
        body: JSON.stringify({
          department: workspaceDepartment,
          selected_files: selectedAnalysisFiles.map(({ id, name, kind }) => ({ id, name, kind })),
          selected_file_types: selectedAnalysisFiles.flatMap((file) => {
            const dataType = departmentTypes.find((type) => type.id === selectedTypes[fileKey(file)]);
            return dataType?.is_generic
              ? [{
                  id: file.id,
                  kind: file.kind,
                  data_type_id: dataType.id,
                }]
              : [];
          }),
        }),
      }, user?.csrf_token);
      setNotice(result.detail);
      if (result.execution_report) {
        setReportDetails((current) => ({ ...current, [result.execution_report!.id]: result.execution_report! }));
      }
      await load();
      setWarnings((current) => [...new Set([...current, ...(result.warnings ?? [])])]);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "La synchronisation intelligente a échoué.");
    } finally {
      setAutoSyncBusy(false);
    }
  };

  const toggleReport = async (report: ExecutionReport) => {
    setExpandedReport(report.id);
    if (reportDetails[report.id]?.details) return;
    setLoadingReport(report.id);
    try {
      const detail = await api<ExecutionReport>(`/api/processing/reports/${report.id}/`);
      setReportDetails((current) => ({ ...current, [report.id]: detail }));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Impossible de charger le rapport.");
      setExpandedReport(null);
    } finally {
      setLoadingReport(null);
    }
  };

  const downloadReport = async (report: ExecutionReport, format: "csv" | "anomalies") => {
    try {
      await downloadExecutionFile(
        `/api/processing/reports/${report.id}/?export=${format}`,
        `etl-bondy-${format}-${report.id}.csv`,
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Le téléchargement du rapport a échoué.");
    }
  };

  const downloadReportJson = async (report: ExecutionReport) => {
    try {
      await downloadExecutionFile(
        `/api/processing/reports/${report.id}/`,
        `etl-bondy-report-${report.id}.json`,
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Le téléchargement du rapport a échoué.");
    }
  };

  const retryReport = async (report: ExecutionReport) => {
    setAutoSyncBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await api<AutoSyncResult>("/api/google/auto-sync/", {
        method: "POST",
        body: JSON.stringify({
          department: report.department,
          selected_files: report.source_files.map(({ id, name, kind }) => ({ id, name, kind })),
          selected_file_types: [],
        }),
      }, user?.csrf_token);
      setNotice(result.detail);
      if (result.execution_report) {
        setReportDetails((current) => ({ ...current, [result.execution_report!.id]: result.execution_report! }));
      }
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "La relance du lot a échoué.");
    } finally {
      setAutoSyncBusy(false);
    }
  };

  const dismissReportFile = async (report: ExecutionReport, sessionId: number) => {
    try {
      const result = await api<{ detail: string }>(`/api/processing/reports/${report.id}/`, {
        method: "PATCH",
        body: JSON.stringify({ session_id: sessionId }),
      }, user?.csrf_token);
      setReportDetails((current) => {
        const currentReport = current[report.id] ?? report;
        return {
          ...current,
          [report.id]: {
            ...currentReport,
            details: currentReport.details?.map((item) =>
              item.session_id === sessionId ? { ...item, review_dismissed: true } : item,
            ),
          },
        };
      });
      setNotice(result.detail);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Impossible de retirer ce fichier de la liste à vérifier.");
    }
  };

  const run = async (session: ProcessingSession) => {
    setActiveSession(session.id);
    setNotice("");
    setError("");
    try {
      const result = await api<ProcessingResult>("/api/processing/run/", {
        method: "POST",
        body: JSON.stringify({ session_id: session.id, department: workspaceDepartment }),
      }, user?.csrf_token);
      const anomalyCount = (result.rows_in_error ?? 0) + (result.rows_for_review ?? 0);
      setNotice(
        `${result.sheets_scanned ?? 1} feuille(s) relue(s), ${result.rows_scanned ?? result.rows_processed ?? 0} ligne(s) lue(s). ` +
        `${result.rows_valid ?? 0} validée(s), ${anomalyCount} ligne(s) avec anomalie ` +
        `(${result.rows_in_error ?? 0} à corriger, ${result.rows_for_review ?? 0} à vérifier).`,
      );
      setAnomalyRows((current) => {
        const next = { ...current };
        for (const id of result.session_ids ?? [session.id]) delete next[id];
        return next;
      });
      setExpandedAnomalies(null);
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Le traitement de la session a échoué.");
    } finally {
      setActiveSession(null);
    }
  };

  const toggleAnomalies = async (session: ProcessingSession) => {
    if (expandedAnomalies === session.id) {
      setExpandedAnomalies(null);
      return;
    }
    setExpandedAnomalies(session.id);
    if (anomalyRows[session.id]) return;

    setLoadingAnomalies(session.id);
    try {
      const rows = await api<ProcessingRow[]>(`/api/sessions/${session.id}/rows/?anomalies=1`);
      setAnomalyRows((current) => ({ ...current, [session.id]: rows }));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Impossible de charger les anomalies du fichier.");
      setExpandedAnomalies(null);
    } finally {
      setLoadingAnomalies(null);
    }
  };

  return (
    <div className="processing-page">
      <section className="processing-intro">
        <div className="processing-intro-icon"><Activity size={21} /></div>
        <div className="processing-intro-copy">
          <h2>Fichiers du compte Google</h2>
          <p>
            {accountStatus === "loading"
              ? "Vérification du compte Google…"
              : accountStatus === "missing"
                ? "Compte Google Workspace Bondy non lié"
                : accountStatus === "error"
                  ? "Liaison Google impossible à vérifier"
                  : accountEmail}
          </p>
        </div>
        <button className="button button-outline" disabled={scanning} onClick={() => void load()}>
          {scanning ? <LoaderCircle size={16} className="spin" /> : <RefreshCw size={16} />}
          Actualiser
        </button>
        <button className="button button-primary" disabled={autoSyncBusy || scanning || !selectedAnalysisFiles.length} onClick={() => void autoSync()}>
          {autoSyncBusy ? <LoaderCircle size={16} className="spin" /> : <Sparkles size={16} />}
          {autoSyncBusy ? "Collecte et contrôle…" : `Analyser ${selectedAnalysisFiles.length} fichier(s) sélectionné(s)`}
        </button>
      </section>

      {selectedFiles && (
        <div className="processing-selection">
          <strong>{files.length} fichier(s) transmis depuis Importations</strong>
          <span>Vous pouvez encore modifier la sélection avant de lancer l’analyse dans l’espace {departmentLabel}.</span>
        </div>
      )}

      {notice && <div className="processing-notice success"><CheckCircle2 size={17} />{notice}</div>}
      {error && <div className="processing-notice error">{error}</div>}
      {warnings.length > 0 && (
        <button className="processing-warning-link" onClick={() => setShowWarnings(true)}>
          <AlertTriangle size={14} /> {warnings.length} avertissement(s) à consulter
        </button>
      )}

      <section className="panel execution-reports">
        <div className="panel-heading">
          <div>
            <h2>Rapports d’exécution · {departmentLabel}</h2>
            <p>Rapports archivés après chaque collecte, contrôle ou relance.</p>
          </div>
          <span className="processing-count">{executionReports.length}</span>
        </div>
        {executionReports.length === 0 ? (
          <div className="processing-empty compact"><span>Aucun rapport pour cet espace de travail.</span></div>
        ) : (
          <div className="execution-report-list">
            {executionReports.map((report) => {
              const statusLabel = report.status === "SUCCEEDED" ? "Réussie"
                : report.status === "PARTIAL" ? "Partielle"
                  : report.status === "NEEDS_REVIEW" ? "À vérifier" : "Échec";
              return (
                <article className="execution-report" key={report.id}>
                  <div className="execution-report-heading">
                    <div>
                      <strong>{statusLabel} · {dateLabel(report.started_at)}</strong>
                      <span>{report.summary.files_selected} fichier(s) · {report.summary.rows_processed} ligne(s) contrôlée(s) · {report.summary.rows_in_error + report.summary.rows_for_review} anomalie(s)</span>
                    </div>
                    <div className="execution-report-actions">
                      <button className="button button-outline button-small" onClick={() => void toggleReport(report)}>
                        Consulter le rapport
                      </button>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      <section className="panel processing-panel">
        <div className="panel-heading">
          <div><h2>Fichiers disponibles · {departmentLabel}</h2><p>Cochez les fichiers à analyser parmi Drive, Google Sheets et Gmail.</p></div>
          <span className="processing-count">{files.length}</span>
        </div>
        {scanning ? (
          <div className="processing-empty"><LoaderCircle size={22} className="spin" /><span>Recherche des fichiers du compte connecté…</span></div>
        ) : files.length === 0 ? (
          <div className="processing-empty">
            <CloudDownload size={23} />
            <strong>Aucun fichier Excel ou Google Sheets trouvé</strong>
            <span>Vérifiez que le compte Google est autorisé et que des fichiers Bondy sont accessibles dans Drive ou Gmail.</span>
            {accountStatus === "missing" && <a className="button button-primary" href={`${API_BASE}/api/auth/google/login/?link=1`}>Lier le compte Google</a>}
          </div>
        ) : departmentTypes.length === 0 ? (
          <div className="processing-notice error">Aucun type de données exploitable n'est disponible pour cet import.</div>
        ) : (
          <>
          <div className="processing-selection-controls">
            <span>{selectedAnalysisFiles.length} fichier(s) sélectionné(s) pour {departmentLabel}</span>
            <button
              className="button button-outline button-small"
              onClick={() => {
                const next = new Map(analysisSelection.map((file) => [`${file.kind}:${file.id}`, file]));
                for (const file of filteredFiles) next.set(fileKey(file), { id: file.id, name: file.name, kind: file.kind });
                onAnalysisSelectionChange([...next.values()]);
              }}
              disabled={!filteredFiles.length || filteredFiles.every((file) => selectedAnalysisKeys.has(fileKey(file)))}
            >
              Sélectionner les résultats
            </button>
            <button
              className="button button-outline button-small"
              onClick={() => onAnalysisSelectionChange([])}
              disabled={!selectedAnalysisFiles.length}
            >
              Tout désélectionner
            </button>
          </div>
          <div className="processing-file-filters">
            <label className="processing-search">
              <Search size={16} />
              <input
                type="search"
                value={fileSearch}
                onChange={(event) => setFileSearch(event.target.value)}
                placeholder="Rechercher par nom ou source…"
                aria-label="Rechercher un fichier"
              />
            </label>
            <button className="button button-outline button-small" onClick={() => setShowFileFilters(true)}>
              <Filter size={14} /> Filtres{activeFileFilterCount > 0 ? ` (${activeFileFilterCount})` : ""}
            </button>
            {(fileKindFilter !== "all" || fileImportFilter !== "all" || fileSelectionFilter !== "all") && (
              <button
                className="button button-outline button-small"
                onClick={() => {
                  setFileKindFilter("all");
                  setFileImportFilter("all");
                  setFileSelectionFilter("all");
                }}
              >
                <X size={14} /> Effacer
              </button>
            )}
            <span className="processing-filter-count">{filteredFiles.length} résultat(s)</span>
          </div>
          {departmentTypes.every((type) => type.is_generic) && (
            <div className="processing-notice info">
              Aucun schéma métier n'est configuré pour {departmentLabel} : les fichiers restent dans cet espace sans mapping métier.
            </div>
          )}
          {filteredFiles.length === 0 ? (
            <div className="processing-empty compact"><span>Aucun fichier ne correspond aux critères. Modifiez ou effacez les filtres.</span></div>
          ) : <div className="processing-file-list">
            {visibleFiles.map((file) => (
              <div className="processing-file" key={fileKey(file)}>
                <input
                  type="checkbox"
                  className="processing-file-checkbox"
                  checked={selectedAnalysisKeys.has(fileKey(file))}
                  onChange={(event) => toggleAnalysisFile(file, event.target.checked)}
                  aria-label={`Sélectionner ${file.name} pour analyse`}
                />
                <span className="processing-file-icon"><Database size={17} /></span>
                <div className="processing-file-name">
                  <strong title={file.name}>{file.name}</strong>
                  <span>{file.location} · {modifiedLabel(file.modified_at)}{file.imported ? " · Déjà importé" : ""}</span>
                </div>
                <label className="processing-file-type">
                  <span className="visually-hidden">Type de données pour {file.name}</span>
                  <select
                    value={selectedTypes[fileKey(file)] ?? ""}
                    onChange={(event) => setSelectedTypes((current) => ({
                      ...current,
                      [fileKey(file)]: event.target.value,
                    }))}
                    disabled={!departmentTypes.length || activeFile !== ""}
                  >
                    {departmentTypes.length === 0 ? (
                      <option value="">Aucun type configuré</option>
                    ) : departmentTypes.map((type) => (
                      <option key={type.id} value={type.id}>
                        {type.name} · {type.department === "BLUE" ? "Mangrove" : "Reboisement"}
                      </option>
                    ))}
                  </select>
                </label>
                <button
                  className="button button-primary button-small"
                  disabled={!departmentTypes.length || activeFile !== ""}
                  onClick={() => void importFile(file)}
                >
                  {activeFile === fileKey(file) ? <LoaderCircle size={14} className="spin" /> : <CloudDownload size={14} />}
                  Importer
                </button>
              </div>
            ))}
          </div>
          }
          <footer className="processing-pagination">
            <label>
              <span>Lignes par page :</span>
              <select
                value={filesPerPage}
                onChange={(event) => {
                  setFilesPerPage(Number(event.target.value));
                  setFilesPage(0);
                }}
              >
                {[10, 25, 50, 100].map((pageSize) => (
                  <option key={pageSize} value={pageSize}>{pageSize}</option>
                ))}
              </select>
            </label>
            <span className="processing-pagination-range">
              {firstVisibleFile}–{lastVisibleFile} sur {filteredFiles.length}
            </span>
            <button
              className="processing-pagination-button"
              aria-label="Page précédente"
              disabled={currentFilesPage === 0}
              onClick={() => setFilesPage(currentFilesPage - 1)}
            >
              <ChevronLeft size={18} />
            </button>
            <button
              className="processing-pagination-button"
              aria-label="Page suivante"
              disabled={currentFilesPage >= filesPageCount - 1}
              onClick={() => setFilesPage(currentFilesPage + 1)}
            >
              <ChevronRight size={18} />
            </button>
          </footer>
          </>
        )}
      </section>

      <section className="panel processing-history">
        <div className="panel-heading">
          <div><h2>Imports récents</h2><p>Les fichiers importés apparaissent ici.</p></div>
          <button className="icon-button" title="Actualiser" onClick={() => void load()}><RefreshCw size={16} /></button>
        </div>
        {sessions.length === 0 ? (
          <div className="processing-empty compact"><span>Aucun fichier importé pour {departmentLabel}.</span></div>
        ) : (
          <div className="table-scroll">
            <table>
              <thead><tr><th>FICHIER</th><th>DÉPARTEMENT</th><th>LIGNES</th><th>STATUT</th><th>DATE</th><th></th></tr></thead>
              <tbody>
                {sessions.map((session) => (
                  <Fragment key={session.id}>
                    <tr>
                      <td><strong>{session.file_name}</strong></td>
                      <td>{session.department === "MANGROVE" ? "Mangrove" : "Reboisement"}</td>
                      <td>{session.total_rows}</td>
                      <td><Status value={session.status} /></td>
                      <td>{dateLabel(session.created_at)}</td>
                      <td className="processing-row-actions">
                        {session.google_url && (
                          <a
                            className="button button-primary button-small processing-google-link"
                            href={session.google_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            title={`Ouvrir directement ${session.file_name} dans Google Sheets ou Drive`}
                          >
                            <ExternalLink size={14} /> Ouvrir dans Google
                          </a>
                        )}
                        <button
                          className="button button-outline button-small"
                          onClick={onOpenIntegration}
                          title={`Ouvrir la page d’intégration ERP pour ${session.file_name}`}
                        >
                          <Database size={14} /> Intégration ERP
                        </button>
                        {(session.error_rows > 0 || session.review_rows > 0) && (
                          <button
                            className="button button-outline button-small"
                            onClick={() => void toggleAnomalies(session)}
                          >
                            {loadingAnomalies === session.id
                              ? <LoaderCircle size={14} className="spin" />
                              : `${session.error_rows + session.review_rows} anomalie(s)`}
                          </button>
                        )}
                        <button
                          className="button button-outline button-small"
                          disabled={activeSession !== null || session.status === "INTEGRATED"}
                          onClick={() => void run(session)}
                        >
                          {activeSession === session.id ? <LoaderCircle size={14} className="spin" /> : <Play size={14} />}
                          {activeSession === session.id ? "Traitement…" : "Traiter"}
                        </button>
                      </td>
                    </tr>
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {showFileFilters && (
        <ProcessingDialog title="Filtrer les fichiers" onClose={() => setShowFileFilters(false)}>
          <div className="processing-dialog-filters">
            <label>
              Format
              <select value={fileKindFilter} onChange={(event) => setFileKindFilter(event.target.value)}>
                <option value="all">Tous les formats</option>
                <option value="GOOGLE_SHEET">Google Sheets</option>
                <option value="FICHIER_DRIVE">Fichiers Drive</option>
                <option value="PIECE_JOINTE_GMAIL">Pièces jointes Gmail</option>
              </select>
            </label>
            <label>
              État de l’import
              <select value={fileImportFilter} onChange={(event) => setFileImportFilter(event.target.value)}>
                <option value="all">Tous</option>
                <option value="not-imported">Non importés</option>
                <option value="imported">Déjà importés</option>
              </select>
            </label>
            <label>
              Sélection pour analyse
              <select value={fileSelectionFilter} onChange={(event) => setFileSelectionFilter(event.target.value)}>
                <option value="all">Tous</option>
                <option value="selected">Sélectionnés</option>
                <option value="unselected">Non sélectionnés</option>
              </select>
            </label>
            <button
              className="button button-outline"
              onClick={() => {
                setFileKindFilter("all");
                setFileImportFilter("all");
                setFileSelectionFilter("all");
              }}
            >
              Effacer les filtres
            </button>
          </div>
        </ProcessingDialog>
      )}

      {showWarnings && (
        <ProcessingDialog title="Avertissements de l’analyse" onClose={() => setShowWarnings(false)}>
          <ul className="processing-dialog-warning-list">
            {warnings.map((warning) => <li key={warning}>{warning}</li>)}
          </ul>
        </ProcessingDialog>
      )}

      {expandedReport && (
        <ProcessingDialog
          title="Rapport d’exécution"
          onClose={() => setExpandedReport(null)}
        >
          {(() => {
            const report = executionReports.find((item) => item.id === expandedReport);
            if (!report) return <p>Ce rapport n’est plus disponible.</p>;
            const details = reportDetails[report.id] ?? report;
            return (
              <>
                <div className="processing-dialog-summary">
                  <p><strong>Statut :</strong> {report.status === "SUCCEEDED" ? "Réussie" : report.status === "PARTIAL" ? "Partielle" : report.status === "NEEDS_REVIEW" ? "À vérifier" : "Échec"}</p>
                  <p><strong>Date :</strong> {dateLabel(report.started_at)} · {report.summary.duration_seconds} secondes</p>
                  <p><strong>Fichiers analysés :</strong> {report.summary.files_scanned} sur {report.summary.files_selected}</p>
                  <p><strong>Lignes contrôlées :</strong> {report.summary.rows_processed} · <strong>Anomalies :</strong> {report.summary.rows_in_error + report.summary.rows_for_review}</p>
                  <p><strong>Corrections proposées :</strong> {report.summary.rows_cleaned} · <strong>Lots créés :</strong> {report.summary.sessions_created}</p>
                </div>
                {report.summary.erp_status === "NOT_CONFIGURED" && (
                  <p className="processing-notice info">
                    L’envoi vers l’ERP n’est pas configuré. Les données validées restent disponibles dans l’application.
                  </p>
                )}
                <div className="processing-dialog-actions">
                  <button className="button button-outline button-small" onClick={() => void downloadReport(report, "csv")}><FileDown size={14} /> Rapport CSV</button>
                  <button className="button button-outline button-small" onClick={() => void downloadReportJson(report)}><Download size={14} /> Rapport JSON</button>
                  <button className="button button-outline button-small" onClick={() => void downloadReport(report, "anomalies")}>Télécharger les anomalies</button>
                  {report.summary.execution_type === "AUTOMATIC_COLLECTION" && report.status !== "SUCCEEDED" && report.source_files.length > 0 && (
                    <button className="button button-outline button-small" disabled={autoSyncBusy} onClick={() => void retryReport(report)}>
                      <RefreshCw size={13} /> Relancer le lot
                    </button>
                  )}
                </div>
                {loadingReport === report.id ? (
                  <div className="processing-empty compact"><LoaderCircle size={18} className="spin" /><span>Chargement du détail…</span></div>
                ) : (
                  <div className="execution-report-details">
                    {details.source_files.map((file) => (
                      <span className="execution-source-file" key={`${file.kind}:${file.id}`}>{file.name}</span>
                    ))}
                    {details.warnings.length > 0 && <ul>{details.warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul>}
                    {details.details?.filter((item) => !item.review_dismissed).map((item) => {
                      const session = sessions.find((candidate) => candidate.id === item.session_id);
                      return (
                        <div className="execution-report-file" key={item.session_id}>
                          <div>
                            <strong>{item.file_name}</strong>
                            <span>{item.validated_rows} valides · {item.error_rows} en erreur · {item.review_rows} à vérifier</span>
                            {item.idempotency_reference && <span>Référence anti-doublon : {item.idempotency_reference}</span>}
                          </div>
                          {item.erp_references.length > 0 && <small>Références ERP : {item.erp_references.join(", ")}</small>}
                          {item.anomalies.map((anomaly) => (
                            <p key={`${item.session_id}:${anomaly.row_number}`}>
                              Ligne {anomaly.row_number}{anomaly.columns.length ? ` · ${anomaly.columns.join(", ")}` : ""}
                              {" — "}{anomaly.message || "Vérification requise"}
                            </p>
                          ))}
                          {(item.error_rows > 0 || item.review_rows > 0) && (
                            <div className="processing-report-file-actions">
                              {session && (
                                <button className="button button-outline button-small" disabled={activeSession !== null} onClick={() => void run(session)}>
                                  <Play size={13} /> Relancer le traitement
                                </button>
                              )}
                              {report.department === "GREEN" && (
                                <button
                                  className="button button-outline button-small processing-dismiss-file"
                                  onClick={() => void dismissReportFile(report, item.session_id)}
                                >
                                  <X size={13} /> Retirer de la liste à vérifier
                                </button>
                              )}
                            </div>
                          )}
                        </div>
                      );
                    })}
                    {(!details.details || details.details.length === 0) && !loadingReport && (
                      <p>Aucune session n’a été créée pour cette exécution.</p>
                    )}
                    {details.details?.length && details.details.every((item) => item.review_dismissed) && (
                      <p>Tous les fichiers à vérifier ont été retirés de cette liste. L’historique et les données restent conservés.</p>
                    )}
                  </div>
                )}
              </>
            );
          })()}
        </ProcessingDialog>
      )}

      {expandedAnomalies !== null && (
        <ProcessingDialog
          title="Anomalies à vérifier"
          onClose={() => setExpandedAnomalies(null)}
        >
          <p className="processing-dialog-description">
            {(anomalyRows[expandedAnomalies] ?? []).length} ligne(s) avec anomalie.
            Les cellules à corriger sont en rouge et celles à vérifier en jaune ;
            le fichier original dans Drive reste inchangé.
          </p>
          {loadingAnomalies === expandedAnomalies ? (
            <div className="processing-empty compact"><LoaderCircle size={18} className="spin" /><span>Chargement des anomalies…</span></div>
          ) : (anomalyRows[expandedAnomalies] ?? []).length === 0 ? (
            <p>Aucune ligne signalée pour ce fichier.</p>
          ) : (
            <div className="processing-anomaly-list">
              {(anomalyRows[expandedAnomalies] ?? []).map((row) => (
                <article className={`processing-anomaly ${row.status === "REJECTED" ? "is-error" : "needs-review"}`} key={row.id}>
                  <div className="processing-anomaly-heading">
                    <strong>Ligne {row.row_number}</strong>
                    <Status value={row.status} />
                  </div>
                  <p>{row.validation_message || "Vérification humaine nécessaire."}</p>
                  <div className="processing-anomaly-grid-scroll">
                    <table className="processing-anomaly-grid">
                      <thead><tr><th>Champ</th><th>Valeur lue</th></tr></thead>
                      <tbody>
                        {Object.entries(row.raw_data ?? {}).map(([column, value]) => {
                          const flagged = (row.anomaly_columns ?? []).includes(column);
                          const valueLabel = value && typeof value === "object"
                            ? JSON.stringify(value)
                            : String(value ?? "");
                          return (
                            <tr key={column}>
                              <th scope="row">{column}</th>
                              <td className={flagged
                                ? row.status === "REJECTED" ? "anomaly-cell-error" : "anomaly-cell-review"
                                : ""}
                              >{valueLabel || "—"}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </article>
              ))}
            </div>
          )}
        </ProcessingDialog>
      )}
    </div>
  );
}
