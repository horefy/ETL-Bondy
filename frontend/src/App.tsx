import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import {
  Activity, AlertTriangle, ArrowRight,
  CheckCircle2, ChevronDown, CircleHelp, CloudDownload, Database, FolderOpen,
  FileSpreadsheet, Files, LayoutDashboard, ListChecks, LoaderCircle, LockKeyhole,
  KeyRound, List, LogOut, Menu, Plus, RefreshCw, RotateCcw, Search, Settings2, ShieldCheck, Sparkles, Trash2,
  Users, X,
} from "lucide-react";
import { Processing } from "./Processing";
import "./logout-confirm.css";
import "./integration.css";

export const API_BASE = "http://127.0.0.1:8000";

type UserInfo = {
  authenticated: boolean;
  email?: string;
  name?: string;
  role?: string;
  csrf_token?: string;
};

type Page = "dashboard" | "imports" | "integration" | "configuration" | "administration" | "processing";
type WorkspaceDepartment = "BLUE" | "GREEN";
type ERPConnectionStatus = "checking" | "connected" | "disconnected" | "unconfigured";
type ImportSession = {
  id: number;
  file_name: string;
  department: "MANGROVE" | "REFORESTATION";
  status: string;
  total_rows: number;
  validated_rows: number;
  error_rows: number;
  created_at: string;
};
type DashboardData = {
  sessions_in_progress: number;
  validated_rows: number;
  error_rows: number;
  integrated_rows: number;
  department?: WorkspaceDepartment | null;
  recent_sessions: ImportSession[];
  recent_alerts: { id: number; message: string; created_at: string }[];
};
type Log = { id: number; created_at: string; row_number: number; target_table: string; status: string; erp_id: string; message: string };
type ERPReadyFile = {
  session_id: number;
  data_type_id: string;
  file_name: string;
  created_at: string;
  total_rows: number;
  validated_rows: number;
  rejected_rows: number;
  review_rows: number;
  data_type: string;
  target_table: string;
  erp_form: string;
  section: string;
  mapping_count: number;
  mapping_configured: boolean;
  excluded_from_erp?: boolean;
};
type ERPFileDataType = {
  id: string;
  code: string;
  name: string;
  department: WorkspaceDepartment;
  target_table: string;
  erp_form: string;
  section: string;
  mappings: FieldMapping[];
};
type ConfigDataType = {
  id: string;
  code: string;
  name: string;
  department: WorkspaceDepartment;
  target_table: string;
  erp_form: string;
  section: string;
  is_generic: boolean;
  mappings: FieldMapping[];
  source_columns: string[];
  mapping_warnings: string[];
  rules: { field_name: string; rule_type: string; parameters: Record<string, unknown>; severity: string }[];
};
type ERPFieldOption = { name: string; type: string; kind: string; required: boolean; list: boolean; id: boolean; has_default: boolean };
type ERPFormOption = { code: string; name: string; target_table: string; section: string; model?: string; fields?: string[]; field_details?: ERPFieldOption[]; relations?: { name: string; model: string; from: string[]; to: string[] }[]; actual_table_found?: boolean; schema_drift_fields?: string[] };
type FieldMapping = {
  source_column: string;
  target_field: string;
  value_type: string;
  required: boolean;
  transformation?: string | null;
};
type DriveFileSelection = {
  id: string;
  name: string;
  kind: "FICHIER_DRIVE" | "GOOGLE_SHEET";
};
type DriveFolder = { id: string; name: string; parent_id: string | null };
type DriveFolderCatalog = {
  folders: DriveFolder[];
  files: (DriveFileSelection & { parent_id: string | null })[];
  warnings: string[];
};
const DRIVE_CATALOG_STORAGE_KEY = "bondy-drive-catalog";

function readDriveCatalog(email: string): DriveFolderCatalog | null {
  try {
    const stored = sessionStorage.getItem(DRIVE_CATALOG_STORAGE_KEY);
    if (!stored) return null;
    const cached = JSON.parse(stored) as { email?: string; catalog?: DriveFolderCatalog };
    if (
      cached.email === email &&
      Array.isArray(cached.catalog?.folders) &&
      Array.isArray(cached.catalog.files) &&
      Array.isArray(cached.catalog.warnings)
    ) {
      return cached.catalog;
    }
  } catch {
    return null;
  }
  return null;
}

function storeDriveCatalog(email: string, catalog: DriveFolderCatalog | null) {
  try {
    if (catalog) {
      sessionStorage.setItem(DRIVE_CATALOG_STORAGE_KEY, JSON.stringify({ email, catalog }));
    } else {
      sessionStorage.removeItem(DRIVE_CATALOG_STORAGE_KEY);
    }
  } catch {
    // Keep the in-memory catalog usable when browser storage is unavailable.
  }
}
const navItems: { id: Page; label: string; icon: typeof LayoutDashboard }[] = [
  { id: "dashboard", label: "Tableau de bord", icon: LayoutDashboard },
  { id: "imports", label: "Importations", icon: Files },
  { id: "processing", label: "Traitement", icon: Activity },
  { id: "integration", label: "Intégration ERP", icon: Database },  
  { id: "configuration", label: "Configuration", icon: Settings2 },
  // { id: "administration", label: "Administration", icon: Users },
  
];
const demoDashboard: DashboardData = {
  sessions_in_progress: 2, validated_rows: 248, error_rows: 12, integrated_rows: 1834,
  department: "GREEN",
  recent_sessions: [
    { id: 21, file_name: "plantations_mangrove_oct.xlsx", department: "MANGROVE", status: "IN_REVIEW", total_rows: 186, validated_rows: 142, error_rows: 5, created_at: new Date().toISOString() },
    { id: 20, file_name: "reboisement_zone_nord.xlsx", department: "REFORESTATION", status: "PROCESSING", total_rows: 102, validated_rows: 88, error_rows: 7, created_at: new Date(Date.now() - 86400000).toISOString() },
    { id: 19, file_name: "mangrove_site_03.xlsx", department: "MANGROVE", status: "INTEGRATED", total_rows: 94, validated_rows: 94, error_rows: 0, created_at: new Date(Date.now() - 172800000).toISOString() },
  ],
  recent_alerts: [
    { id: 1, message: "5 lignes nécessitent une vérification dans plantations_mangrove_oct.xlsx", created_at: new Date().toISOString() },
    { id: 2, message: "Connexion Google Drive à configurer pour activer la synchronisation", created_at: new Date(Date.now() - 3600000).toISOString() },
  ],
};

export async function api<T>(url: string, init?: RequestInit, csrfToken?: string): Promise<T> {
  const apiUrl = url.startsWith("/api/") ? `${API_BASE}${url}` : url;
  const headers = new Headers(init?.headers);
  if (init?.method && !["GET", "HEAD", "OPTIONS"].includes(init.method.toUpperCase()) && csrfToken) {
    headers.set("X-CSRFToken", csrfToken);
  }
  if (!headers.has("Content-Type") && !(init?.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(apiUrl, {
    ...init,
    credentials: "include",
    headers,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({})) as { detail?: string };
    throw new ApiError(body.detail ?? `Erreur du serveur (${response.status})`, response.status);
  }
  return response.json() as Promise<T>;
}
export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "ApiError";
  }
}
export const dateLabel = (iso: string) => new Date(iso).toLocaleDateString("fr-FR", { day: "2-digit", month: "short", year: "numeric" });
const statusNames: Record<string, string> = {
  PENDING: "En attente", PROCESSING: "En traitement", IN_REVIEW: "À valider",
  VALIDATED: "Validé", REJECTED: "Rejeté", INTEGRATED: "Intégré", FAILED: "Échec",
};
export function Status({ value }: { value: string }) {
  const group = value === "INTEGRATED" || value === "VALIDATED" ? "success" : value === "FAILED" || value === "REJECTED" ? "danger" : value === "PROCESSING" ? "progress" : value === "IN_REVIEW" ? "review" : "pending";
  return <span className={`status status-${group}`}><i />{statusNames[value] ?? value}</span>;
}
const workspaceLabel = (department: WorkspaceDepartment) =>
  department === "BLUE" ? "Bleue · Mangrove" : "Green · Reboisement";

function EtlLogo({ className = "" }: { className?: string }) {
  return (
    <svg
      className={`etl-logo ${className}`}
      viewBox="0 0 64 64"
      role="img"
      aria-label="Logo ETL Bondy"
      xmlns="http://www.w3.org/2000/svg"
    >
      <rect x="2" y="2" width="60" height="60" rx="17" fill="#26324a" />
      <path d="M20 22h9m6 0h9M20 42h9m6 0h9" stroke="#a9b5c9" strokeWidth="2.5" strokeLinecap="round" />
      <path d="m31 19 4 3-4 3m0 14 4 3-4 3" fill="none" stroke="#a9b5c9" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      <rect x="8" y="15" width="14" height="14" rx="4" fill="#2f9d79" />
      <rect x="25" y="15" width="14" height="14" rx="4" fill="#4a91d1" />
      <rect x="42" y="15" width="14" height="14" rx="4" fill="#e99a57" />
      <rect x="8" y="35" width="14" height="14" rx="4" fill="#2f9d79" />
      <rect x="25" y="35" width="14" height="14" rx="4" fill="#4a91d1" />
      <rect x="42" y="35" width="14" height="14" rx="4" fill="#e99a57" />
      <text x="15" y="24.5" textAnchor="middle" fill="#fff" fontSize="7" fontWeight="800" fontFamily="Arial, sans-serif">E</text>
      <text x="32" y="24.5" textAnchor="middle" fill="#fff" fontSize="7" fontWeight="800" fontFamily="Arial, sans-serif">T</text>
      <text x="49" y="24.5" textAnchor="middle" fill="#fff" fontSize="7" fontWeight="800" fontFamily="Arial, sans-serif">L</text>
      <text x="15" y="44.5" textAnchor="middle" fill="#fff" fontSize="7" fontWeight="800" fontFamily="Arial, sans-serif">E</text>
      <text x="32" y="44.5" textAnchor="middle" fill="#fff" fontSize="7" fontWeight="800" fontFamily="Arial, sans-serif">T</text>
      <text x="49" y="44.5" textAnchor="middle" fill="#fff" fontSize="7" fontWeight="800" fontFamily="Arial, sans-serif">L</text>
      <path d="M14 54h36" stroke="#dce4ef" strokeWidth="2" strokeLinecap="round" />
    </svg>
  );
}

function App() {
  const [page, setPage] = useState<Page>("dashboard");
  const [dashboard, setDashboard] = useState<DashboardData>(demoDashboard);
  const [sessions, setSessions] = useState<ImportSession[]>(demoDashboard.recent_sessions);
  const [logs, setLogs] = useState<Log[]>([]);
  const [connected, setConnected] = useState(false);
  const [erpConnection, setErpConnection] = useState<ERPConnectionStatus>("checking");
  const [workspaceDataReady, setWorkspaceDataReady] = useState(false);
  const [notice, setNotice] = useState("");
  const [noticeKind, setNoticeKind] = useState<"success" | "info" | "error">("info");
  const [mobileNav, setMobileNav] = useState(false);
  const [department, setDepartment] = useState("REFORESTATION");
  const [workspaceDepartment, setWorkspaceDepartment] = useState<WorkspaceDepartment>("GREEN");
  const [user, setUser] = useState<UserInfo | null>(null);
  const [authChecking, setAuthChecking] = useState(true);
  const [logoutConfirmation, setLogoutConfirmation] = useState(false);
  const [selectedDriveFiles, setSelectedDriveFiles] = useState<
    Record<WorkspaceDepartment, DriveFileSelection[] | null>
  >({ BLUE: null, GREEN: null });
  const [analysisSelections, setAnalysisSelections] = useState<
    Record<WorkspaceDepartment, DriveFileSelection[]>
  >({ BLUE: [], GREEN: [] });
  const [driveCatalog, setDriveCatalog] = useState<DriveFolderCatalog | null>(null);
  const cancelLogoutRef = useRef<HTMLButtonElement>(null);
  const loadedWorkspaceDepartmentRef = useRef<WorkspaceDepartment | null>(null);
  const workspaceDepartmentRef = useRef(workspaceDepartment);
  const [authError, setAuthError] = useState(() => new URLSearchParams(window.location.search).get("auth_error") ?? "");

  const checkAuth = async () => {
    try {
      const data = await api<UserInfo>(`${API_BASE}/api/auth/me/`);
      setUser(data);
      setDriveCatalog(data.email ? readDriveCatalog(data.email) : null);
      setAuthError("");
      window.history.replaceState({}, "", window.location.pathname);
      await loadData();
    } catch {
      setUser(null);
      setDriveCatalog(null);
      storeDriveCatalog("", null);
    } finally {
      setAuthChecking(false);
    }
  };

  const handleGoogleLogin = () => {
    window.location.href = `${API_BASE}/api/auth/google/login/`;
  };

  const handleLogout = () => {
    storeDriveCatalog(user?.email ?? "", null);
    setDriveCatalog(null);
    window.location.href = `${API_BASE}/api/auth/logout/`;
  };

  const updateDriveCatalog = (catalog: DriveFolderCatalog) => {
    setDriveCatalog(catalog);
    if (user?.email) storeDriveCatalog(user.email, catalog);
  };

  const selectWorkspaceDepartment = (value: WorkspaceDepartment) => {
    if (value === workspaceDepartment) return;
    workspaceDepartmentRef.current = value;
    loadedWorkspaceDepartmentRef.current = null;
    setWorkspaceDepartment(value);
    setDepartment(value === "BLUE" ? "MANGROVE" : "REFORESTATION");
    setSessions([]);
    setLogs([]);
    setDashboard({
      sessions_in_progress: 0,
      validated_rows: 0,
      error_rows: 0,
      integrated_rows: 0,
      department: value,
      recent_sessions: [],
      recent_alerts: [],
    });
    setWorkspaceDataReady(!connected);
  };
  const setImportsDepartment = (value: string) => {
    selectWorkspaceDepartment(value === "MANGROVE" ? "BLUE" : "GREEN");
  };

  useEffect(() => {
    if (!logoutConfirmation) return;

    cancelLogoutRef.current?.focus();
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setLogoutConfirmation(false);
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [logoutConfirmation]);

  const loadData = useCallback(async () => {
    try {
      const [summary, imports, integrationLogs] = await Promise.all([
        api<DashboardData>(`/api/dashboard/?department=${workspaceDepartment}`),
        api<{ results?: ImportSession[] } | ImportSession[]>(
          `/api/sessions/?department=${workspaceDepartment}`,
        ),
        api<{ results?: Log[] } | Log[]>(
          `/api/logs/?department=${workspaceDepartment}`,
        ),
      ]);
      if (workspaceDepartmentRef.current !== workspaceDepartment) return;
      setDashboard(summary);
      setSessions(Array.isArray(imports) ? imports : imports.results ?? []);
      setLogs(Array.isArray(integrationLogs) ? integrationLogs : integrationLogs.results ?? []);
      loadedWorkspaceDepartmentRef.current = workspaceDepartment;
      setConnected(true);
    } catch {
      if (workspaceDepartmentRef.current === workspaceDepartment) {
        setConnected(false);
        setSessions([]);
        setLogs([]);
        setDashboard({
          sessions_in_progress: 0,
          validated_rows: 0,
          error_rows: 0,
          integrated_rows: 0,
          department: workspaceDepartment,
          recent_sessions: [],
          recent_alerts: [],
        });
      }
    } finally {
      if (workspaceDepartmentRef.current === workspaceDepartment) setWorkspaceDataReady(true);
    }
  }, [workspaceDepartment]);
  const checkERPConnection = useCallback(async () => {
    try {
      const result = await api<{ status: ERPConnectionStatus; connected: boolean }>("/api/erp/connection/");
      setErpConnection(result.status);
    } catch {
      setErpConnection("disconnected");
    }
  }, []);

  useEffect(() => { void checkAuth(); }, []);
  useEffect(() => {
    if (!user?.authenticated) return;
    void checkERPConnection();
    const timer = window.setInterval(() => void checkERPConnection(), 30_000);
    return () => window.clearInterval(timer);
  }, [user?.authenticated, checkERPConnection]);
  useEffect(() => {
    if (connected && loadedWorkspaceDepartmentRef.current !== workspaceDepartment) {
      void loadData();
    }
  }, [connected, loadData, workspaceDepartment]);

  const pageTitle = navItems.find((item) => item.id === page)?.label ?? "";

  if (authChecking) {
    return (
      <div className="login-page">
        <div className="login-card">
          <div className="login-spinner"></div>
          <p className="login-loading">Vérification de votre session…</p>
        </div>
      </div>
    );
  }

  if (!user || !user.authenticated) {
    return <LoginPage onGoogleLogin={handleGoogleLogin} error={authError} />;
  }

  return (
    <div className="app-shell">
      <aside className={`sidebar ${mobileNav ? "sidebar-open" : ""}`}>
        <div className="brand"><div className="brand-mark"><EtlLogo /></div><div><strong>ETL <span>Bondy</span></strong><small>DATA PIPELINE</small></div></div>
        <div className="workspace">
          <span className="workspace-label">Espace de travail</span>
          <div className="workspace-options" role="group" aria-label="Département de travail">
            <button
              className={workspaceDepartment === "BLUE" ? "active" : ""}
              aria-pressed={workspaceDepartment === "BLUE"}
              onClick={() => selectWorkspaceDepartment("BLUE")}
            >
              Bleue
            </button>
            <button
              className={workspaceDepartment === "GREEN" ? "active" : ""}
              aria-pressed={workspaceDepartment === "GREEN"}
              onClick={() => selectWorkspaceDepartment("GREEN")}
            >
              Green
            </button>
          </div>
        </div>
        <p className="nav-caption">ESPACE PRINCIPAL</p>
        <nav>
          {navItems.map(({ id, label, icon: Icon }) => (
            <button key={id} className={`nav-link ${page === id ? "active" : ""}`} onClick={() => { setPage(id); setMobileNav(false); }}>
              <Icon size={18} strokeWidth={1.8} /><span>{label}</span>
              {id === "imports" && <span className="nav-count">{sessions.length}</span>}
            </button>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <div className="help-card"><div className="help-icon"><CircleHelp size={17} /></div><strong>Besoin d'aide ?</strong><p>Consultez le guide d'utilisation du portail.</p><button onClick={() => { setNotice("Guide d'utilisation : importez vos fichiers puis validez les lignes. L'ERP les récupérera via sa file API."); setNoticeKind("info"); }}>Voir le guide <ArrowRight size={14} /></button></div>
          <div className="user-card"><div className="avatar">{user.name?.charAt(0).toUpperCase() || "U"}</div><div className="user-copy"><strong>{user.name || "Utilisateur"}</strong><small>{user.email || ""} · ETL Bondy</small></div><button title="Déconnexion" aria-label="Déconnexion" className="icon-button" onClick={() => setLogoutConfirmation(true)}><LogOut size={17} /></button></div>
        </div>
      </aside>
      {mobileNav && <button className="nav-scrim" aria-label="Fermer le menu" onClick={() => setMobileNav(false)} />}
      {logoutConfirmation && (
        <div
          className="logout-dialog-backdrop"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setLogoutConfirmation(false);
          }}
        >
          <section
            className="logout-dialog"
            role="dialog"
            aria-modal="true"
            aria-labelledby="logout-dialog-title"
            aria-describedby="logout-dialog-description"
          >
            <div className="logout-dialog-icon"><LogOut size={21} /></div>
            <h2 id="logout-dialog-title">Confirmer la déconnexion</h2>
            <p id="logout-dialog-description">Voulez-vous vraiment vous déconnecter de ETL Bondy ?</p>
            <div className="logout-dialog-actions">
              <button
                ref={cancelLogoutRef}
                className="button button-outline"
                onClick={() => setLogoutConfirmation(false)}
              >
                Annuler
              </button>
              <button className="button logout-dialog-confirm" onClick={handleLogout}>
                <LogOut size={15} /> Se déconnecter
              </button>
            </div>
          </section>
        </div>
      )}
      <main className="main">
        <header className="topbar"><button className="mobile-menu icon-button" onClick={() => setMobileNav(!mobileNav)} aria-label="Ouvrir le menu"><Menu size={20} /></button><div className="breadcrumbs">Portail <span>/</span> <strong>{pageTitle}</strong></div><div className="top-actions"><span className={`api-state ${connected ? "online" : ""}`} title="Connexion au backend ETL"><i />{connected ? "ETL actif" : "Mode aperçu"}</span><span className={`api-state erp-api-state ${erpConnection}`} role="status" aria-live="polite" title={erpConnection === "unconfigured" ? "Dans ETL/backend/.env : ERP_API_BASE_URL et ERP_API_TOKEN. Dans ERP-Bondy/erp/.env : reprendre cette clé pour ETL_API_KEY." : "Vérification authentifiée de l’API REST ERP Bondy"}><i />{erpConnection === "connected" ? "ERP Connecté" : erpConnection === "checking" ? "Vérification ERP" : erpConnection === "unconfigured" ? "ERP non configuré" : "ERP hors ligne"}</span><button className="icon-button" title="Actualiser" onClick={() => { void loadData(); void checkERPConnection(); }}><RefreshCw size={17} /></button><div className="top-avatar">{user.name?.charAt(0).toUpperCase() || "U"}</div></div></header>
        <div className="content">
          <div className="page-heading"><div><p className="eyebrow">{new Intl.DateTimeFormat("fr-FR", { weekday: "long", day: "numeric", month: "long", year: "numeric" }).format(new Date())}</p><h1>{page === "dashboard" ? `Bonjour, ${user.name?.split(" ")[0] || "Admin"}` : pageTitle}<span className="heading-dot">.</span></h1><p className="subtitle">{page === "dashboard" ? `Activité de l’espace ${workspaceLabel(workspaceDepartment)}.` : pageDescriptions[page]}</p></div><div className="heading-actions"><button className="button button-outline" onClick={() => void loadData()}><RefreshCw size={16} /> Actualiser</button></div></div>
          {!connected && <div className="preview-banner"><div className="preview-icon"><AlertTriangle size={17} /></div><div><strong>Mode aperçu</strong><span>Les chiffres affichés sont des exemples. Démarrez l'API Django pour accéder à vos données.</span></div><button className="banner-close" onClick={() => { setNotice("Démarrez le backend : cd backend && python manage.py runserver"); setNoticeKind("info"); }} aria-label="Informations"><CircleHelp size={16} /></button></div>}
          {notice && <div className={`notice notice-${noticeKind}`}><span>{notice}</span><button onClick={() => setNotice("")} aria-label="Fermer"><X size={15} /></button></div>}
          {page === "dashboard" && (
            workspaceDataReady
              ? <Dashboard dashboard={dashboard} workspaceDepartment={workspaceDepartment} setPage={setPage} />
              : <WorkspaceLoading department={workspaceDepartment} />
          )}
          {page === "imports" && (
            <Imports
              sessions={sessions}
              department={department}
              setDepartment={setImportsDepartment}
              catalog={driveCatalog}
              setCatalog={updateDriveCatalog}
              selectedFiles={selectedDriveFiles[workspaceDepartment] ?? []}
              onSelectionChange={(update) => {
                setSelectedDriveFiles((current) => ({
                  ...current,
                  [workspaceDepartment]: update(current[workspaceDepartment] ?? []),
                }));
              }}
              onAnalyze={(files) => {
                setSelectedDriveFiles((current) => ({ ...current, [workspaceDepartment]: files }));
                setAnalysisSelections((current) => ({ ...current, [workspaceDepartment]: files }));
                setPage("processing");
              }}
            />
          )}
          {page === "integration" && (
            workspaceDataReady
              ? <Integration logs={logs} workspaceDepartment={workspaceDepartment} onRefresh={loadData} onConfigure={() => setPage("configuration")} csrfToken={user?.csrf_token} />
              : <WorkspaceLoading department={workspaceDepartment} />
          )}
          {page === "configuration" && <Configuration workspaceDepartment={workspaceDepartment} csrfToken={user?.csrf_token} />}
          {page === "administration" && <Administration />}
          {page === "processing" && (
            <Processing
              user={user}
              selectedFiles={selectedDriveFiles[workspaceDepartment]}
              analysisSelection={analysisSelections[workspaceDepartment]}
              onAnalysisSelectionChange={(files) => {
                setAnalysisSelections((current) => ({ ...current, [workspaceDepartment]: files }));
              }}
              workspaceDepartment={workspaceDepartment}
              onOpenIntegration={() => setPage("integration")}
            />
          )}
          <footer className="footer"><span>© 2026 ETL Bondy · Plateforme de données</span><span className="footer-status"><ShieldCheck size={14} /> Données protégées</span></footer>
        </div>
      </main>
    </div>
  );
}

const pageDescriptions: Record<Page, string> = {
  dashboard: "", imports: "Suivez vos fichiers Excel et validez les données avant leur intégration.",
  integration: "Envoyez les lignes validées vers l'ERP Bondy et suivez leur statut.",
  configuration: "Gérez les règles de contrôle, le mapping ERP et les dossiers surveillés.",
  administration: "Gérez les utilisateurs et leurs droits d'accès au portail.",
  processing: "Collectez les données depuis les sources Google autorisées et appliquez les règles configurées.",
};
function WorkspaceLoading({ department }: { department: WorkspaceDepartment }) {
  return <div className="processing-empty"><LoaderCircle size={22} className="spin" /><span>Chargement des données {workspaceLabel(department)}…</span></div>;
}
function Dashboard({ dashboard, workspaceDepartment, setPage }: {
  dashboard: DashboardData;
  workspaceDepartment: WorkspaceDepartment;
  setPage: (page: Page) => void;
}) {
  const metrics = [
    { label: "Sessions en cours", value: dashboard.sessions_in_progress.toLocaleString("fr-FR"), hint: "À traiter", icon: Activity, color: "lavender" },
    { label: "Lignes validées", value: dashboard.validated_rows.toLocaleString("fr-FR"), hint: "Prêtes à intégrer", icon: CheckCircle2, color: "green" },
    { label: "Lignes en erreur", value: dashboard.error_rows.toLocaleString("fr-FR"), hint: "À vérifier", icon: AlertTriangle, color: "orange" },
    { label: "Déjà intégrées", value: dashboard.integrated_rows.toLocaleString("fr-FR"), hint: "Dans l'ERP Bondy", icon: Database, color: "blue" },
  ];
  return <>
    <section className="metric-grid">{metrics.map(({ label, value, hint, icon: Icon, color }) => <article className="metric-card" key={label}><div className={`metric-icon ${color}`}><Icon size={19} /></div><span className="metric-label">{label}</span><strong className="metric-value">{value}</strong><span className="metric-hint"><i />{hint}</span></article>)}</section>
    <div className="workspace-data-heading"><span className={`dept-dot ${workspaceDepartment === "BLUE" ? "mangrove" : "reforest"}`} />Données de l’espace {workspaceLabel(workspaceDepartment)}</div>
    <div className="dashboard-grid"><section className="panel sessions-panel"><div className="panel-heading"><div><h2>Sessions récentes · {workspaceLabel(workspaceDepartment)}</h2><p>Uniquement les imports de cet espace de travail</p></div><button className="text-button" onClick={() => setPage("imports")}>Toutes les sessions <ArrowRight size={15} /></button></div><SessionsTable sessions={dashboard.recent_sessions} compact /></section><section className="panel alerts-panel"><div className="panel-heading"><div><h2>Dernières alertes</h2><p>{workspaceLabel(workspaceDepartment)}</p></div><span className="alert-count">{dashboard.recent_alerts.length}</span></div><div className="alerts-list">{dashboard.recent_alerts.map((alert) => <div className="alert-item" key={alert.id}><span className="alert-symbol"><AlertTriangle size={16} /></span><div><p>{alert.message}</p><small>{dateLabel(alert.created_at)}</small></div></div>)}{dashboard.recent_alerts.length === 0 && <p className="empty-copy">Aucune alerte à signaler.</p>}</div><button className="alert-link" onClick={() => setPage("imports")}>Consulter les importations <ArrowRight size={14} /></button></section></div>
    <section className="quick-start"><div className="quick-icon"><CloudDownload size={19} /></div><div><strong>Prêt à traiter de nouvelles données ?</strong><span>Collectez-les depuis les sources Google configurées.</span></div><button className="button button-primary" onClick={() => setPage("processing")}>Ouvrir le traitement <ArrowRight size={15} /></button></section>
  </>;
}
function SessionsTable({ sessions, compact = false }: { sessions: ImportSession[]; compact?: boolean }) {
  if (!sessions.length) return <div className="empty-state"><Files size={24} /><strong>Aucune session</strong><span>Collectez une source Google configurée pour démarrer.</span></div>;
  return <div className="table-scroll"><table><thead><tr><th>FICHIER</th><th>DÉPARTEMENT</th><th>LIGNES</th><th>STATUT</th><th>DATE</th></tr></thead><tbody>{sessions.slice(0, compact ? 3 : undefined).map((session) => <tr key={session.id}><td><div className="file-name"><span className="file-icon"><FileSpreadsheet size={16} /></span><strong>{session.file_name}</strong></div></td><td><span className={`department-badge ${session.department === "MANGROVE" ? "badge-mangrove" : "badge-reforest"}`}>{session.department === "MANGROVE" ? "Mangrove" : "Reboisement"}</span></td><td><strong>{session.total_rows}</strong><small className="row-detail"> · {session.validated_rows} validées</small></td><td><Status value={session.status} /></td><td className="date-cell">{dateLabel(session.created_at)}</td></tr>)}</tbody></table></div>;
}
function Imports({ sessions, department, setDepartment, catalog, setCatalog, selectedFiles, onSelectionChange, onAnalyze }: {
  sessions: ImportSession[];
  department: string;
  setDepartment: (value: string) => void;
  catalog: DriveFolderCatalog | null;
  setCatalog: (catalog: DriveFolderCatalog) => void;
  selectedFiles: DriveFileSelection[];
  onSelectionChange: (update: (current: DriveFileSelection[]) => DriveFileSelection[]) => void;
  onAnalyze: (files: DriveFileSelection[]) => void;
}) {
  const [loadingFolders, setLoadingFolders] = useState(!catalog);
  const [folderError, setFolderError] = useState("");
  const [simpleDriveView, setSimpleDriveView] = useState(false);
  const [expandedFolders, setExpandedFolders] = useState<Set<string>>(new Set());
  const [driveSearch, setDriveSearch] = useState("");
  const [driveKindFilter, setDriveKindFilter] = useState("all");
  const [driveSelectionFilter, setDriveSelectionFilter] = useState("all");

  const loadFolders = async () => {
    setLoadingFolders(true);
    setFolderError("");
    try {
      setCatalog(await api<DriveFolderCatalog>("/api/google/drive/folders/"));
    } catch (reason) {
      setFolderError(reason instanceof Error ? reason.message : "Impossible de charger les dossiers Google Drive.");
    } finally {
      setLoadingFolders(false);
    }
  };

  useEffect(() => {
    if (!catalog) void loadFolders();
  }, []);

  const foldersByParent = new Map<string | null, DriveFolder[]>();
  for (const folder of catalog?.folders ?? []) {
    const parent = catalog?.folders.some((candidate) => candidate.id === folder.parent_id)
      ? folder.parent_id
      : null;
    foldersByParent.set(parent, [...(foldersByParent.get(parent) ?? []), folder]);
  }
  const filesByParent = new Map<string, DriveFolderCatalog["files"]>();
  for (const file of catalog?.files ?? []) {
    if (file.parent_id) filesByParent.set(file.parent_id, [...(filesByParent.get(file.parent_id) ?? []), file]);
  }
  const subtreeIds = (folderId: string): string[] => [
    folderId,
    ...(foldersByParent.get(folderId) ?? []).flatMap((folder) => subtreeIds(folder.id)),
  ];
  const folderPath = (folder: DriveFolder): string => {
    const parent = catalog?.folders.find((candidate) => candidate.id === folder.parent_id);
    return parent ? `${folderPath(parent)} / ${folder.name}` : folder.name;
  };
  const filesInFolder = (folderId: string) => subtreeIds(folderId).flatMap((id) =>
    (filesByParent.get(id) ?? []).map((file) => ({
      ...file,
      folderName: catalog?.folders.find((folder) => folder.id === id)?.name ?? "",
    })),
  );
  const selectedFileIds = new Set(selectedFiles.map((file) => file.id));
  const normalizedDriveSearch = driveSearch.trim().toLocaleLowerCase("fr");
  const filteredCatalogFiles = (catalog?.files ?? []).filter((file) => {
    const matchesSearch = !normalizedDriveSearch
      || file.name.toLocaleLowerCase("fr").includes(normalizedDriveSearch)
      || (file.parent_id ? folderPath(catalog?.folders.find((folder) => folder.id === file.parent_id) ?? {
        id: "",
        name: "",
        parent_id: null,
      }).toLocaleLowerCase("fr").includes(normalizedDriveSearch) : false);
    const matchesKind = driveKindFilter === "all"
      || (driveKindFilter === "sheets" ? file.kind === "GOOGLE_SHEET" : file.kind !== "GOOGLE_SHEET");
    const isSelected = selectedFileIds.has(file.id);
    const matchesSelection = driveSelectionFilter === "all"
      || (driveSelectionFilter === "selected" ? isSelected : !isSelected);
    return matchesSearch && matchesKind && matchesSelection;
  });
  const filteredFileIds = new Set(filteredCatalogFiles.map((file) => file.id));
  const folderMatchesFilter = (folderId: string): boolean =>
    filesInFolder(folderId).some((file) => filteredFileIds.has(file.id));
  const filteredFolders = (catalog?.folders ?? []).filter((folder) =>
    folderMatchesFilter(folder.id)
    || (!!normalizedDriveSearch && folderPath(folder).toLocaleLowerCase("fr").includes(normalizedDriveSearch)),
  );
  const uniqueFiles = (catalog?.files ?? []).filter((file) => selectedFileIds.has(file.id));

  const toggleFolder = (folderId: string, checked: boolean) => {
    const descendantFileIds = subtreeIds(folderId).flatMap((id) =>
      (filesByParent.get(id) ?? []).map((file) => file.id),
    );
    onSelectionChange((current) => {
      const next = new Map(current.map((file) => [file.id, file]));
      if (checked) {
        for (const file of catalog?.files ?? []) {
          if (descendantFileIds.includes(file.id)) next.set(file.id, file);
        }
      } else {
        for (const id of descendantFileIds) next.delete(id);
      }
      return [...next.values()];
    });
  };

  const toggleFile = (fileId: string, checked: boolean) => {
    const file = catalog?.files.find((item) => item.id === fileId);
    if (!file) return;
    onSelectionChange((current) => {
      const next = new Map(current.map((item) => [item.id, item]));
      if (checked) next.set(fileId, file);
      else next.delete(fileId);
      return [...next.values()];
    });
  };

  const isFolderSelected = (folderId: string) => {
    const descendantFileIds = subtreeIds(folderId).flatMap((id) =>
      (filesByParent.get(id) ?? []).map((file) => file.id),
    );
    return descendantFileIds.length > 0 && descendantFileIds.every((id) => selectedFileIds.has(id));
  };

  const renderFile = (file: DriveFolderCatalog["files"][number], simple = false) => (
    <label className={simple ? "drive-simple-file" : "drive-file-row"} key={file.id}>
      <input
        type="checkbox"
        checked={selectedFileIds.has(file.id)}
        onChange={(event) => toggleFile(file.id, event.target.checked)}
        aria-label={`Sélectionner ${file.name} pour analyse`}
      />
      <FileSpreadsheet size={14} />
      <span>{file.name}</span>
    </label>
  );

  const renderFolder = (folder: DriveFolder, depth = 0): ReactNode => {
    if (!filteredFolders.some((candidate) => candidate.id === folder.id)) return null;
    return (
      <div className="drive-folder-node" key={folder.id}>
        <label className="drive-folder-row" style={{ paddingLeft: `${12 + depth * 20}px` }}>
          <input
            type="checkbox"
            checked={isFolderSelected(folder.id)}
            onChange={(event) => toggleFolder(folder.id, event.target.checked)}
          />
          <FolderOpen size={16} />
          <span>{folder.name}</span>
          <small>{filesInFolder(folder.id).filter((file) => filteredFileIds.has(file.id)).length} fichier(s)</small>
        </label>
        {(filesByParent.get(folder.id) ?? []).filter((file) => filteredFileIds.has(file.id)).map((file) => renderFile(file))}
        {(foldersByParent.get(folder.id) ?? []).map((child) => renderFolder(child, depth + 1))}
      </div>
    );
  };

  return <>
    <section className="action-card"><div className="action-card-icon"><CloudDownload size={21} /></div><div className="action-card-copy"><h2>Fichiers Google Drive</h2><p>Cochez uniquement les fichiers à analyser. Vous pouvez aussi sélectionner un dossier pour cocher tous ses fichiers et ceux de ses sous-dossiers.</p></div><div className="action-card-buttons"><button className="button button-outline" disabled={loadingFolders} onClick={() => void loadFolders()}><RefreshCw size={15} className={loadingFolders ? "spin" : ""} /> Actualiser Drive</button></div></section>
    <section className="panel drive-folder-panel">
      <div className="panel-heading">
        <div><h2>Contenu de Google Drive</h2><p>{catalog ? `${catalog.folders.length} dossier(s), ${catalog.files.length} fichier(s) pris en charge` : "Chargement des dossiers..."}</p></div>
        <div className="drive-folder-actions">
          <div className="drive-view-toggle" role="group" aria-label="Mode d'affichage des dossiers">
            <button
              className={`button button-small ${simpleDriveView ? "button-primary" : "button-outline"}`}
              aria-pressed={simpleDriveView}
              onClick={() => setSimpleDriveView(true)}
            >
              <List size={14} /> Vue simple
            </button>
            <button
              className={`button button-small ${!simpleDriveView ? "button-primary" : "button-outline"}`}
              aria-pressed={!simpleDriveView}
              onClick={() => setSimpleDriveView(false)}
            >
              <FolderOpen size={14} /> Arborescence
            </button>
          </div>
          <button className="button button-primary" disabled={!uniqueFiles.length || loadingFolders} onClick={() => onAnalyze(uniqueFiles)}>
            <ArrowRight size={15} /> Analyser {uniqueFiles.length} fichier(s) dans Traitement
          </button>
        </div>
      </div>
      {folderError && <p className="drive-folder-error">{folderError}</p>}
      {catalog?.warnings.map((warning) => <p className="drive-folder-warning" key={warning}>{warning}</p>)}
      <div className="drive-filter-bar">
        <label className="drive-search">
          <Search size={16} />
          <input
            type="search"
            value={driveSearch}
            onChange={(event) => setDriveSearch(event.target.value)}
            placeholder="Rechercher un fichier ou un dossier…"
            aria-label="Rechercher dans Google Drive"
          />
        </label>
        <label className="drive-filter-select">
          <span>Type</span>
          <select value={driveKindFilter} onChange={(event) => setDriveKindFilter(event.target.value)}>
            <option value="all">Tous les formats</option>
            <option value="sheets">Google Sheets</option>
            <option value="excel">Excel / CSV</option>
          </select>
        </label>
        <label className="drive-filter-select">
          <span>Sélection</span>
          <select value={driveSelectionFilter} onChange={(event) => setDriveSelectionFilter(event.target.value)}>
            <option value="all">Tous les fichiers</option>
            <option value="selected">Sélectionnés</option>
            <option value="unselected">Non sélectionnés</option>
          </select>
        </label>
        {(driveSearch || driveKindFilter !== "all" || driveSelectionFilter !== "all") && (
          <button
            className="button button-outline button-small"
            onClick={() => {
              setDriveSearch("");
              setDriveKindFilter("all");
              setDriveSelectionFilter("all");
            }}
          >
            <X size={14} /> Effacer
          </button>
        )}
        <span className="drive-filter-count">{filteredCatalogFiles.length} résultat(s)</span>
      </div>
      {loadingFolders ? (
        <div className="empty-state"><LoaderCircle size={21} className="spin" /><span>Chargement des dossiers et fichiers Drive…</span></div>
      ) : catalog && (catalog.folders.length || catalog.files.length) && filteredCatalogFiles.length ? (
        simpleDriveView ? (
          <div className="drive-folder-simple-list">
            {filteredCatalogFiles.filter((file) => !file.parent_id).map((file) => renderFile(file, true))}
            {filteredFolders.filter((folder) => !catalog.folders.some((candidate) => candidate.id === folder.parent_id))
              .sort((a, b) => folderPath(a).localeCompare(folderPath(b), "fr")).map((folder) => {
              const folderFiles = filesInFolder(folder.id).filter((file) => filteredFileIds.has(file.id));
              const expanded = expandedFolders.has(folder.id);
              return (
                <article className="drive-simple-item" key={folder.id}>
                  <div className="drive-simple-row">
                    <label className="drive-simple-select">
                      <input
                        type="checkbox"
                        checked={isFolderSelected(folder.id)}
                        onChange={(event) => toggleFolder(folder.id, event.target.checked)}
                      />
                      <FolderOpen size={17} />
                      <span title={folderPath(folder)}>{folderPath(folder)}</span>
                    </label>
                    <small>{folderFiles.length} fichier(s)</small>
                    <button
                      className="drive-content-toggle"
                      aria-expanded={expanded}
                      disabled={!folderFiles.length}
                      onClick={() => setExpandedFolders((current) => {
                        const next = new Set(current);
                        if (next.has(folder.id)) next.delete(folder.id);
                        else next.add(folder.id);
                        return next;
                      })}
                    >
                      {expanded ? "Masquer" : "Contenu"}
                    </button>
                  </div>
                  {expanded && (
                    <div className="drive-simple-content">
                      {folderFiles.map((file) => (
                        <label className="drive-simple-file" key={file.id}>
                          <input
                            type="checkbox"
                            checked={selectedFileIds.has(file.id)}
                            onChange={(event) => toggleFile(file.id, event.target.checked)}
                            aria-label={`Sélectionner ${file.name} pour analyse`}
                          />
                          <FileSpreadsheet size={14} />
                          <span>{file.name}</span>
                          {file.folderName !== folder.name && <small>{file.folderName}</small>}
                        </label>
                      ))}
                    </div>
                  )}
                </article>
              );
            })}
          </div>
        ) : (
          <div className="drive-folder-tree">
            {filteredCatalogFiles.filter((file) => !file.parent_id).map((file) => renderFile(file))}
            {(foldersByParent.get(null) ?? []).filter((folder) => filteredFolders.some((item) => item.id === folder.id)).map((folder) => renderFolder(folder))}
          </div>
        )
      ) : !folderError ? (
        <div className="empty-state"><FolderOpen size={23} /><strong>{catalog?.files.length ? "Aucun fichier ne correspond à ces filtres" : "Aucun dossier Drive trouvé"}</strong><span>{catalog?.files.length ? "Essayez d'autres mots-clés ou effacez les filtres." : "Vérifiez que le compte Google est lié et qu'il a accès aux dossiers Bondy."}</span></div>
      ) : null}
    </section>
    <div className="filter-row"><div><h2>Sessions collectées · {department === "MANGROVE" ? "Bleue / Mangrove" : "Green / Reboisement"}</h2><p>{sessions.length} session{sessions.length > 1 ? "s" : ""} dans cet espace de travail</p></div><div className="filter-controls"><label className="select-control"><span>Département :</span><select value={department} onChange={(event) => setDepartment(event.target.value)}><option value="MANGROVE">Mangrove</option><option value="REFORESTATION">Reboisement</option></select><ChevronDown size={14} /></label></div></div>
    <section className="panel table-panel"><SessionsTable sessions={sessions} /></section>
    <p className="info-note"><LockKeyhole size={14} /> Les fichiers du Drive peuvent être partagés, mais les sessions sont centralisées séparément dans l’espace {department === "MANGROVE" ? "Bleue / Mangrove" : "Green / Reboisement"} sélectionné. Les dépôts locaux restent désactivés.</p>
  </>;
}
function Integration({
  logs,
  workspaceDepartment,
  onRefresh,
  onConfigure,
  csrfToken,
}: {
  logs: Log[];
  workspaceDepartment: WorkspaceDepartment;
  onRefresh: () => Promise<void>;
  onConfigure: () => void;
  csrfToken?: string;
}) {
  const erpDepartment = workspaceDepartment === "BLUE" ? "mangrove" : "reforestation";
  const [readyFiles, setReadyFiles] = useState<ERPReadyFile[]>([]);
  const [excludedFiles, setExcludedFiles] = useState<ERPReadyFile[]>([]);
  const [availableFiles, setAvailableFiles] = useState<ERPReadyFile[]>([]);
  const [showAvailableFiles, setShowAvailableFiles] = useState(false);
  const [loadingReadyFiles, setLoadingReadyFiles] = useState(true);
  const [readyFilesError, setReadyFilesError] = useState("");
  const [fileActionMessage, setFileActionMessage] = useState("");
  const [fileActionError, setFileActionError] = useState("");
  const [removingFileId, setRemovingFileId] = useState<number | null>(null);
  const [showExcludedFiles, setShowExcludedFiles] = useState(false);
  const [centralizing, setCentralizing] = useState(false);
  const [fileTypes, setFileTypes] = useState<ERPFileDataType[]>([]);
  const [selectedFileTypes, setSelectedFileTypes] = useState<Record<number, string>>({});
  const [savingDestination, setSavingDestination] = useState<number | null>(null);

  const loadReadyFiles = useCallback(async () => {
    setLoadingReadyFiles(true);
    setReadyFilesError("");
    try {
      try {
        const config = await api<{ data_types: ERPFileDataType[] }>(
          `/api/google/sources/?department=${workspaceDepartment}`,
        );
        setFileTypes((config.data_types ?? []).filter((type) => Boolean(type.erp_form && type.target_table)));
      } catch {
        setFileTypes([]);
      }
      const [readyResult, excludedResult, availableResult] = await Promise.all([
        api<{ files: ERPReadyFile[] }>(`/api/erp/${erpDepartment}/eligible/`),
        api<{ files: ERPReadyFile[] }>(`/api/erp/${erpDepartment}/eligible/?excluded=1`),
        api<{ files: ERPReadyFile[] }>(`/api/erp/${erpDepartment}/eligible/?available=1`),
      ]);
      const readyIds = new Set((readyResult.files ?? []).map((file) => file.session_id));
      setReadyFiles(readyResult.files ?? []);
      setExcludedFiles(excludedResult.files ?? []);
      setAvailableFiles((availableResult.files ?? []).filter((file) => !readyIds.has(file.session_id) && !file.excluded_from_erp));
      setSelectedFileTypes((current) => {
        const next = { ...current };
        for (const file of readyResult.files ?? []) {
          next[file.session_id] = next[file.session_id] || file.data_type_id || "";
        }
        return next;
      });
    } catch (reason) {
      setReadyFiles([]);
      setExcludedFiles([]);
      setReadyFilesError(reason instanceof Error ? reason.message : "Impossible de charger les fichiers conformes.");
    } finally {
      setLoadingReadyFiles(false);
    }
  }, [erpDepartment]);

  useEffect(() => {
    void loadReadyFiles();
  }, [loadReadyFiles]);

  const removeReadyFile = async (file: ERPReadyFile) => {
    setRemovingFileId(file.session_id);
    setFileActionMessage("");
    setFileActionError("");
    try {
      const result = await api<{ detail: string }>(
        `/api/erp/${erpDepartment}/eligible/${file.session_id}/`,
        { method: "DELETE" },
        csrfToken,
      );
      setReadyFiles((current) => current.filter((item) => item.session_id !== file.session_id));
      setExcludedFiles((current) => [file, ...current]);
      setFileActionMessage(result.detail);
    } catch (reason) {
      setFileActionError(reason instanceof Error ? reason.message : "Impossible de retirer ce fichier de la liste ERP.");
    } finally {
      setRemovingFileId(null);
    }
  };

  const restoreReadyFile = async (file: ERPReadyFile) => {
    setRemovingFileId(file.session_id);
    setFileActionMessage("");
    setFileActionError("");
    try {
      const result = await api<{ detail: string }>(
        `/api/erp/${erpDepartment}/eligible/${file.session_id}/`,
        { method: "POST" },
        csrfToken,
      );
      setExcludedFiles((current) => current.filter((item) => item.session_id !== file.session_id));
      if (excludedFiles.length === 1) setShowExcludedFiles(false);
      setReadyFiles((current) => [file, ...current].sort(
        (left, right) => Date.parse(right.created_at) - Date.parse(left.created_at),
      ));
      setAvailableFiles((current) => current.filter((item) => item.session_id !== file.session_id));
      setFileActionMessage(result.detail);
    } catch (reason) {
      setFileActionError(reason instanceof Error ? reason.message : "Impossible de réintégrer ce fichier dans la liste ERP.");
    } finally {
      setRemovingFileId(null);
    }
  };

  const saveDestination = async (file: ERPReadyFile, openMappingEditor = false) => {
    const dataTypeId = selectedFileTypes[file.session_id];
    if (!dataTypeId) {
      setFileActionError("Choisissez d’abord la section ERP et sa table pour ce fichier.");
      return;
    }
    setSavingDestination(file.session_id);
    setFileActionMessage("");
    setFileActionError("");
    try {
      const result = await api<{ detail: string; mapping_configured: boolean }>(
        `/api/erp/${erpDepartment}/eligible/${file.session_id}/`,
        { method: "PATCH", body: JSON.stringify({ data_type_id: dataTypeId }) },
        csrfToken,
      );
      setFileActionMessage(result.detail);
      await loadReadyFiles();
      if (openMappingEditor) onConfigure();
    } catch (reason) {
      setFileActionError(reason instanceof Error ? reason.message : "Impossible d’enregistrer la destination du fichier.");
    } finally {
      setSavingDestination(null);
    }
  };

  const revalidateFile = async (file: ERPReadyFile) => {
    setSavingDestination(file.session_id);
    setFileActionMessage("");
    setFileActionError("");
    try {
      const result = await api<{ rows_processed?: number; rows_valid?: number; rows_in_error?: number; rows_for_review?: number }>(
        "/api/processing/run/",
        { method: "POST", body: JSON.stringify({ session_id: file.session_id, department: workspaceDepartment }) },
        csrfToken,
      );
      setFileActionMessage(
        `Fichier revalidé : ${result.rows_processed ?? 0} ligne(s), ${result.rows_valid ?? 0} prête(s), ` +
        `${(result.rows_in_error ?? 0) + (result.rows_for_review ?? 0)} anomalie(s).`,
      );
    } catch (reason) {
      setFileActionError(reason instanceof Error ? reason.message : "Impossible de revalider ce fichier.");
    } finally {
      await Promise.all([loadReadyFiles(), onRefresh()]);
      setSavingDestination(null);
    }
  };

  const centralizeReadyFiles = async (sessionIds = readyFiles
    .filter((file) => file.mapping_configured && file.validated_rows > 0
      && selectedFileTypes[file.session_id] === file.data_type_id)
    .map((file) => file.session_id)) => {
    if (!sessionIds.length) {
      setFileActionError("Aucun fichier configuré avec des lignes conformes n’est prêt à centraliser.");
      return;
    }
    setCentralizing(true);
    setFileActionMessage("");
    setFileActionError("");
    try {
      const result = await api<{ detail: string; sent: number; errors: number }>(
        `/api/erp/${erpDepartment}/`,
        { method: "POST", body: JSON.stringify({ session_ids: sessionIds }) },
        csrfToken,
      );
      setFileActionMessage(result.detail);
    } catch (reason) {
      setFileActionError(reason instanceof Error ? reason.message : "La centralisation a échoué.");
    } finally {
      await Promise.all([loadReadyFiles(), onRefresh()]);
      setCentralizing(false);
    }
  };

  return (
    <>
      <section className="integration-callout">
        <div className="integration-art"><Database size={25} /></div>
        <div className="integration-copy">
          <span className="eyebrow">ESPACE {workspaceLabel(workspaceDepartment).toUpperCase()}</span>
          <h2>Centralisation vers l’ERP</h2>
          <p>Choisissez la section ERP et la table de chaque fichier, vérifiez ses mappings, puis centralisez les lignes conformes.</p>
        </div>
        <div className="integration-controls">
          <button className="button button-primary" disabled={loadingReadyFiles || !readyFiles.some((file) => file.mapping_configured && file.validated_rows > 0 && selectedFileTypes[file.session_id] === file.data_type_id) || centralizing} onClick={() => void centralizeReadyFiles()}>
            {centralizing ? <LoaderCircle size={16} className="spin" /> : <Database size={16} />}
            {centralizing ? "Centralisation…" : "Lancer la centralisation"}
          </button>
          <button className="button button-outline" disabled={loadingReadyFiles} onClick={() => void loadReadyFiles()}>
            {loadingReadyFiles ? <LoaderCircle size={16} className="spin" /> : <RefreshCw size={16} />}
            Actualiser les fichiers
          </button>
        </div>
      </section>
      <p className="info-note">
        <FileSpreadsheet size={14} /> Le bouton lance <code>POST /api/erp/{erpDepartment}/</code> et envoie les lignes validées au connecteur REST ERP.
      </p>
      <div className="erp-available-toolbar">
        <button
          className="button button-outline"
          type="button"
          aria-expanded={showAvailableFiles}
          aria-controls="erp-available-files"
          disabled={loadingReadyFiles || !availableFiles.length}
          onClick={() => setShowAvailableFiles((current) => !current)}
        >
          <Plus size={15} /> Fichiers traités disponibles
          <span className="erp-trash-count">{availableFiles.length}</span>
        </button>
      </div>
      {showAvailableFiles && availableFiles.length > 0 && (
        <section className="panel table-panel erp-available-files" id="erp-available-files">
          <div className="erp-ready-files">
            {availableFiles.map((file) => (
              <article className="erp-ready-file" key={file.session_id}>
                <div className="erp-ready-file-icon"><FileSpreadsheet size={19} /></div>
                <div className="erp-ready-file-info">
                  <strong title={file.file_name}>{file.file_name}</strong>
                  <span>Traité le {dateLabel(file.created_at)}</span>
                  <span>{file.validated_rows} ligne(s) conforme(s) · {file.rejected_rows + file.review_rows} anomalie(s)</span>
                  <span>{file.data_type || "Type à définir"} · <code>{file.target_table || "Destination à définir"}</code></span>
                </div>
                <button
                  className="button button-primary button-small"
                  disabled={removingFileId !== null}
                  onClick={() => void restoreReadyFile(file)}
                >
                  {removingFileId === file.session_id ? <LoaderCircle size={14} className="spin" /> : <Plus size={14} />}
                  Ajouter à l’intégration ERP
                </button>
              </article>
            ))}
          </div>
        </section>
      )}
      {(fileActionMessage || fileActionError) && (
        <div className={`processing-notice ${fileActionError ? "error" : "success"}`}>
          {fileActionError ? <AlertTriangle size={16} /> : <CheckCircle2 size={16} />}
          {fileActionError || fileActionMessage}
        </div>
      )}
      <div className="filter-row">
        <div>
          <h2>Fichiers vérifiés · {workspaceLabel(workspaceDepartment)}</h2>
          <p>{readyFiles.length} fichier(s) vérifié(s), dont {readyFiles.filter((file) => file.validated_rows > 0).length} avec des lignes conformes</p>
        </div>
        <button
          className={`erp-trash-toggle${showExcludedFiles ? " is-active" : ""}`}
          type="button"
          disabled={!excludedFiles.length}
          aria-expanded={showExcludedFiles}
          aria-controls="erp-excluded-files"
          title={excludedFiles.length ? "Afficher les fichiers retirés" : "Aucun fichier retiré"}
          onClick={() => setShowExcludedFiles((current) => !current)}
        >
          <Trash2 size={17} />
          <span>Retirés</span>
          <span className="erp-trash-count">{excludedFiles.length}</span>
        </button>
      </div>
      <section className="panel table-panel">
        {loadingReadyFiles ? (
          <div className="empty-state"><LoaderCircle size={20} className="spin" /><span>Recherche des fichiers conformes…</span></div>
        ) : readyFilesError ? (
          <div className="processing-notice error"><AlertTriangle size={16} />{readyFilesError}</div>
        ) : readyFiles.length === 0 ? (
          <div className="empty-state"><Database size={23} /><strong>Aucun fichier vérifié pour {workspaceLabel(workspaceDepartment)}</strong><span>Les fichiers traités apparaîtront ici pour être associés à leur section et leur table ERP.</span></div>
        ) : (
          <div className="erp-ready-files">
            {readyFiles.map((file) => (
              <article className="erp-ready-file" key={file.session_id}>
                <div className="erp-ready-file-icon"><FileSpreadsheet size={19} /></div>
                <div className="erp-ready-file-info">
                  <strong title={file.file_name}>{file.file_name}</strong>
                  <span>Analysé le {dateLabel(file.created_at)}</span>
                  <span>{file.validated_rows} ligne(s) conforme(s){file.rejected_rows || file.review_rows ? ` · ${file.rejected_rows + file.review_rows} ligne(s) exclue(s)` : ""}</span>
                  <span>Destination : {file.section ? `${file.section} · ` : ""}{file.data_type || "Type non classé"} · <code>{file.target_table || "Table à configurer"}</code></span>
                  <span>{file.mapping_count} champ(s) ERP associé(s)</span>
                  <label className="erp-file-destination">
                    Section et table ERP
                    <select
                      aria-label={`Section ERP pour ${file.file_name}`}
                      value={selectedFileTypes[file.session_id] ?? file.data_type_id}
                      onChange={(event) => setSelectedFileTypes((current) => ({ ...current, [file.session_id]: event.target.value }))}
                    >
                      <option value="">Choisir une destination</option>
                      {fileTypes.map((type) => (
                        <option key={type.id} value={type.id}>
                          {type.section} · {type.name} · {type.target_table}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
                <div className="erp-file-actions">
                  <button
                    className="button button-outline button-small"
                    disabled={savingDestination !== null || centralizing}
                    onClick={() => void saveDestination(file)}
                  >
                    {savingDestination === file.session_id ? <LoaderCircle size={14} className="spin" /> : <CheckCircle2 size={14} />}
                    Enregistrer la destination
                  </button>
                  {!file.mapping_configured
                    ? <button className="erp-mapping-needed" disabled={savingDestination !== null} onClick={() => void saveDestination(file, true)}>
                        Enregistrer et configurer les champs
                      </button>
                    : <span className={`erp-ready-badge${selectedFileTypes[file.session_id] !== file.data_type_id ? " is-pending" : ""}`}>
                        {selectedFileTypes[file.session_id] !== file.data_type_id
                          ? "Destination à enregistrer"
                          : file.validated_rows > 0 ? "Prêt" : "À revalider"}
                      </span>}
                  <button
                    className="button button-outline button-small"
                    disabled={savingDestination !== null || centralizing || !file.data_type_id}
                    onClick={() => void revalidateFile(file)}
                  >
                    <RefreshCw size={14} /> Revalider
                  </button>
                  <button
                    className="button button-primary button-small"
                    disabled={!file.mapping_configured || !file.validated_rows || selectedFileTypes[file.session_id] !== file.data_type_id || centralizing || savingDestination !== null}
                    onClick={() => void centralizeReadyFiles([file.session_id])}
                  >
                    <Database size={14} /> Centraliser ce fichier
                  </button>
                </div>
                <button
                  className="button button-outline button-small erp-ready-remove"
                  disabled={removingFileId !== null}
                  title="Retirer ce fichier de la liste ERP sans supprimer ses données"
                  onClick={() => void removeReadyFile(file)}
                >
                  {removingFileId === file.session_id ? <LoaderCircle size={14} className="spin" /> : <Trash2 size={14} />}
                  {removingFileId === file.session_id ? "Retrait…" : "Retirer de la liste"}
                </button>
              </article>
            ))}
          </div>
        )}
      </section>
      {showExcludedFiles && excludedFiles.length > 0 && (
        <>
          <div className="filter-row">
            <div>
              <h2>Fichiers retirés</h2>
              <p>{excludedFiles.length} fichier(s) masqué(s) de la liste de centralisation</p>
            </div>
          </div>
          <section className="panel table-panel" id="erp-excluded-files">
            <div className="erp-ready-files">
              {excludedFiles.map((file) => (
                <article className="erp-ready-file is-excluded" key={file.session_id}>
                  <div className="erp-ready-file-icon"><FileSpreadsheet size={19} /></div>
                  <div className="erp-ready-file-info">
                    <strong title={file.file_name}>{file.file_name}</strong>
                    <span>{file.validated_rows} ligne(s) conforme(s) toujours disponibles</span>
                  </div>
                  <span className="erp-excluded-badge">Retiré</span>
                  <button
                    className="button button-outline button-small"
                    disabled={removingFileId !== null}
                    onClick={() => void restoreReadyFile(file)}
                  >
                    {removingFileId === file.session_id ? <LoaderCircle size={14} className="spin" /> : <RotateCcw size={14} />}
                    Réintégrer
                  </button>
                </article>
              ))}
            </div>
          </section>
        </>
      )}
      <div className="filter-row">
        <div><h2>Journal d'intégration · {workspaceLabel(workspaceDepartment)}</h2><p>Historique du département sélectionné</p></div>
        <button className="button button-outline button-small" onClick={() => void onRefresh()}><RefreshCw size={15} /> Actualiser</button>
      </div>
      <section className="panel table-panel">
        <div className="table-scroll">
          <table>
            <thead><tr><th>DATE</th><th>LIGNE</th><th>TABLE ERP CIBLE</th><th>STATUT</th><th>ID ERP</th><th>MESSAGE</th></tr></thead>
            <tbody>
              {logs.map((log) => (
                <tr key={log.id}>
                  <td className="date-cell">{dateLabel(log.created_at)}</td><td>#{log.row_number}</td>
                  <td><code>{log.target_table}</code></td>
                  <td><Status value={log.status === "OK" ? "INTEGRATED" : "FAILED"} /></td>
                  <td>{log.erp_id || "—"}</td><td className="log-message">{log.message || "—"}</td>
                </tr>
              ))}
              {logs.length === 0 && <tr><td colSpan={6}><div className="empty-state"><Database size={23} /><strong>Aucun journal pour {workspaceLabel(workspaceDepartment)}</strong><span>Les intégrations de cet espace apparaîtront ici.</span></div></td></tr>}
            </tbody>
          </table>
        </div>
      </section>
      <p className="info-note"><LockKeyhole size={14} /> Le connecteur ERP Bondy nécessite un accès technique autorisé pour être activé.</p>
    </>
  );
}
function Configuration({ workspaceDepartment, csrfToken }: { workspaceDepartment: WorkspaceDepartment; csrfToken?: string }) {
  const [dataTypes, setDataTypes] = useState<ConfigDataType[]>([]);
  const [erpForms, setErpForms] = useState<ERPFormOption[]>([]);
  const [erpFormDrafts, setErpFormDrafts] = useState<Record<string, string>>({});
  const [mappingDrafts, setMappingDrafts] = useState<Record<string, FieldMapping[]>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [mappingMessage, setMappingMessage] = useState("");
  const [mappingError, setMappingError] = useState("");
  const [savingMappingId, setSavingMappingId] = useState<string | null>(null);
  const [erpSchemaConnected, setErpSchemaConnected] = useState(false);
  const [erpSchemaSummary, setErpSchemaSummary] = useState("");

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    api<{ data_types: ConfigDataType[]; erp_forms: ERPFormOption[]; erp_schema: { connected: boolean; models_count: number; tables_count: number; relations_count: number } }>(`/api/google/sources/?department=${workspaceDepartment}`)
      .then((result) => {
        if (active) {
          const types = result.data_types ?? [];
          setErpForms(result.erp_forms ?? []);
          setErpSchemaConnected(Boolean(result.erp_schema?.connected));
          setErpSchemaSummary(`${result.erp_schema?.models_count ?? 0} modèles Prisma, ${result.erp_schema?.tables_count ?? 0} tables et ${result.erp_schema?.relations_count ?? 0} relations`);
          setDataTypes(types);
          setMappingDrafts(Object.fromEntries(types.map((item) => [item.id, item.mappings ?? []])));
          setErpFormDrafts(Object.fromEntries(types.map((item) => [item.id, item.erp_form ?? ""])));
        }
      })
      .catch((reason: unknown) => {
        if (active) setError(reason instanceof Error ? reason.message : "Impossible de charger la configuration.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [workspaceDepartment]);

  const updateMapping = (dataTypeId: string, index: number, updates: Partial<FieldMapping>) => {
    setMappingDrafts((current) => ({
      ...current,
      [dataTypeId]: (current[dataTypeId] ?? []).map((mapping, rowIndex) =>
        rowIndex === index ? { ...mapping, ...updates } : mapping,
      ),
    }));
  };

  const saveMappings = async (dataType: ConfigDataType) => {
    setSavingMappingId(dataType.id);
    setMappingMessage("");
    setMappingError("");
    try {
      const result = await api<{ detail: string; mappings: FieldMapping[]; erp_form: string; target_table: string; section: string }>(
        "/api/configuration/mappings/",
        {
          method: "POST",
          body: JSON.stringify({ data_type_id: dataType.id, erp_form: erpFormDrafts[dataType.id] ?? "", mappings: mappingDrafts[dataType.id] ?? [] }),
        },
        csrfToken,
      );
      setMappingDrafts((current) => ({ ...current, [dataType.id]: result.mappings }));
      setErpFormDrafts((current) => ({ ...current, [dataType.id]: result.erp_form }));
      setDataTypes((current) => current.map((item) => item.id === dataType.id ? { ...item, mappings: result.mappings, erp_form: result.erp_form, target_table: result.target_table, section: result.section } : item));
      setMappingMessage(`${dataType.name} : mappings enregistrés.`);
    } catch (reason) {
      setMappingError(reason instanceof Error ? reason.message : "Impossible d’enregistrer les mappings.");
    } finally {
      setSavingMappingId(null);
    }
  };

  const proposeMappings = (dataType: ConfigDataType) => {
    const form = erpForms.find((item) => item.code === (erpFormDrafts[dataType.id] || dataType.erp_form));
    const fields = (form?.field_details ?? []).filter((field) => field.kind !== "object" && !field.id);
    const normalize = (value: string) => value.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLocaleLowerCase().replace(/[^a-z0-9]/g, "");
    const current = mappingDrafts[dataType.id] ?? [];
    const sourceSet = new Set(current.map((item) => normalize(item.source_column)));
    const targetSet = new Set(current.map((item) => normalize(item.target_field)));
    const suggestions: FieldMapping[] = [];
    for (const source of dataType.source_columns ?? []) {
      const matches = fields.filter((field) => normalize(field.name) === normalize(source));
      if (matches.length !== 1 || sourceSet.has(normalize(source))) continue;
      const field = matches[0];
      if (targetSet.has(normalize(field.name))) continue;
      const rawType = field.type.toLocaleLowerCase();
      const valueType = field.list ? "JSON"
        : field.kind === "enum" ? "TEXTE"
        : rawType === "int" || rawType === "bigint" ? "ENTIER"
        : rawType === "float" || rawType === "decimal" ? "DECIMAL"
        : rawType === "boolean" ? "BOOLEEN"
        : rawType === "datetime" ? "DATE"
        : rawType === "json" ? "JSON" : "TEXTE";
      suggestions.push({ source_column: source, target_field: field.name, value_type: valueType, required: false });
      sourceSet.add(normalize(source));
      targetSet.add(normalize(field.name));
    }
    setMappingDrafts((currentDrafts) => ({ ...currentDrafts, [dataType.id]: [...current, ...suggestions] }));
    setMappingMessage(suggestions.length ? `${suggestions.length} correspondance(s) exacte(s) ajoutée(s) pour ${dataType.name}. Vérifiez-les avant l’enregistrement.` : `Aucune correspondance exacte trouvée pour ${dataType.name}.`);
    setMappingError("");
  };

  if (loading) return <WorkspaceLoading department={workspaceDepartment} />;
  if (error) return <div className="processing-notice error">{error}</div>;
  if (!dataTypes.length) {
    return <section className="config-workspace">
      <div className="workspace-data-heading"><span className={`dept-dot ${workspaceDepartment === "BLUE" ? "mangrove" : "reforest"}`} />Configuration de l’espace {workspaceLabel(workspaceDepartment)}</div>
      <AIProviderSettings csrfToken={csrfToken} />
      <div className="processing-empty"><Settings2 size={22} /><strong>Aucun type de données disponible</strong><span>Aucun type de données n'est actif dans l'espace {workspaceLabel(workspaceDepartment)}.</span></div>
    </section>;
  }
  const sectionOrder = workspaceDepartment === "GREEN"
    ? ["Gestion des pépinières", "Pré-registre", "Gestion des plantations", "Commandes clients", "Autres"]
    : ["Gestion des pépinières", "Terrain à restaurer", "Gestion des plantations", "Informations planteurs", "Commandes clients", "Autres"];
  const groupedTypes = sectionOrder
        .map((section) => ({ section, dataTypes: dataTypes.filter((item) => item.section === section) }))
        .filter((group) => group.dataTypes.length > 0);

  return (
    <section className="config-workspace">
      <div className="workspace-data-heading"><span className={`dept-dot ${workspaceDepartment === "BLUE" ? "mangrove" : "reforest"}`} />Configuration de l’espace {workspaceLabel(workspaceDepartment)}</div>
      <p className="info-note">Classez chaque source dans sa section ERP, choisissez la table d’arrivée et reliez ses colonnes aux champs ERP. Les changements s’appliquent aux prochaines analyses ; réanalysez les fichiers déjà traités pour les remapper.</p>
      <AIProviderSettings csrfToken={csrfToken} />
      <div className={`processing-notice ${erpSchemaConnected ? "success" : "error"}`}>
        {erpSchemaConnected ? <CheckCircle2 size={16} /> : <AlertTriangle size={16} />}
        {erpSchemaConnected ? `Schéma ERP connecté : ${erpSchemaSummary} chargés depuis la base.` : "Schéma ERP indisponible : vérifiez l’adresse et la clé API de connexion ERP."}
      </div>
      {(mappingMessage || mappingError) && <div className={`processing-notice ${mappingError ? "error" : "success"}`}>{mappingError ? <AlertTriangle size={16} /> : <CheckCircle2 size={16} />}{mappingError || mappingMessage}</div>}
      {groupedTypes.map((group) => (
      <section className="erp-config-section" key={group.section || "all-types"}>
      {group.section && <h2 className="erp-config-section-title">{group.section}</h2>}
      {group.dataTypes.map((dataType) => (
        <article className="panel config-datatype" key={dataType.id}>
          <div className="panel-heading">
          <div><h2>{dataType.name}</h2><p>{dataType.code} · Destination ERP : <code>{erpForms.find((form) => form.code === (erpFormDrafts[dataType.id] || dataType.erp_form))?.target_table ?? dataType.target_table ?? "À configurer"}</code> · {dataType.is_generic ? "Type générique, à classer" : "Formulaire ERP associé"}</p></div>
            <span className="processing-count">{dataType.department}</span>
          </div>
          {erpForms.length > 0 && (
            <div className="erp-form-config">
              <label htmlFor={`erp-form-${dataType.id}`}>Section et table de destination</label>
              <select id={`erp-form-${dataType.id}`} value={erpFormDrafts[dataType.id] ?? ""} onChange={(event) => setErpFormDrafts((current) => ({ ...current, [dataType.id]: event.target.value }))}>
                <option value="">Choisir une table et un formulaire</option>
                {erpForms.map((form) => <option key={form.code} value={form.code} disabled={erpSchemaConnected && (!form.actual_table_found || Boolean(form.schema_drift_fields?.length))}>{form.section} · {form.name} · {form.target_table}{erpSchemaConnected && (!form.actual_table_found || form.schema_drift_fields?.length) ? " · Structure à vérifier" : ""}</option>)}
              </select>
            </div>
          )}
          <div className="config-datatype-grid">
            <section>
              <h3><ListChecks size={16} /> Règles de validation</h3>
              {dataType.rules.length ? dataType.rules.map((rule, index) => (
                <div className="rule-row" key={`${rule.field_name}-${rule.rule_type}-${index}`}>
                  <div><strong>{rule.field_name} · {rule.rule_type}</strong><small>Gravité : {rule.severity}{Object.keys(rule.parameters).length ? ` · ${JSON.stringify(rule.parameters)}` : ""}</small></div>
                </div>
              )) : <p className="empty-copy">Aucune règle métier configurée.</p>}
            </section>
            <section>
              <h3><Database size={16} /> Mapping des champs</h3>
              <div className="mapping-editor">
                <p className="empty-copy">
                  {erpForms.find((form) => form.code === (erpFormDrafts[dataType.id] || dataType.erp_form))?.model
                    ? `Modèle ERP : ${erpForms.find((form) => form.code === (erpFormDrafts[dataType.id] || dataType.erp_form))?.model}. Champs et relations contrôlés à l’enregistrement.`
                    : "Choisissez une destination ERP pour charger ses champs."}
                </p>
                {dataType.mapping_warnings?.map((warning, index) => <p className="processing-notice error" key={`${dataType.id}-mapping-warning-${index}`}><AlertTriangle size={14} />{warning}</p>)}
                {!!erpForms.find((form) => form.code === (erpFormDrafts[dataType.id] || dataType.erp_form))?.relations?.length && (
                  <p className="empty-copy">Relations détectées : {erpForms.find((form) => form.code === (erpFormDrafts[dataType.id] || dataType.erp_form))?.relations?.map((relation) => `${relation.name} → ${relation.model} (${relation.from.join(", ")} → ${relation.to.join(", ")})`).join(" · ")}</p>
                )}
                <datalist id={`erp-fields-${dataType.id}`}>
                  {(erpForms.find((form) => form.code === (erpFormDrafts[dataType.id] || dataType.erp_form))?.fields ?? []).map((field) => <option key={field} value={field} />)}
                </datalist>
                {(mappingDrafts[dataType.id] ?? []).map((mapping, index) => (
                  <div className="mapping-edit-row" key={`${dataType.id}-${index}`}>
                    <input aria-label="Colonne source" placeholder="Colonne Google Sheets" value={mapping.source_column} onChange={(event) => updateMapping(dataType.id, index, { source_column: event.target.value })} />
                    <ArrowRight size={15} />
                    <input aria-label="Champ cible ERP" list={`erp-fields-${dataType.id}`} placeholder="Champ ERP" value={mapping.target_field} onChange={(event) => updateMapping(dataType.id, index, { target_field: event.target.value })} />
                    <select aria-label="Type de valeur" value={mapping.value_type} onChange={(event) => updateMapping(dataType.id, index, { value_type: event.target.value })}>
                      <option value="TEXTE">Texte</option><option value="ENTIER">Entier</option><option value="DECIMAL">Décimal</option><option value="DATE">Date</option><option value="BOOLEEN">Booléen</option><option value="GPS">GPS</option><option value="JSON">JSON</option>
                    </select>
                    <label className="mapping-required"><input type="checkbox" checked={mapping.required} onChange={(event) => updateMapping(dataType.id, index, { required: event.target.checked })} /> Obligatoire</label>
                    <button className="icon-button mapping-delete" type="button" title="Supprimer ce mapping" aria-label="Supprimer ce mapping" onClick={() => setMappingDrafts((current) => ({ ...current, [dataType.id]: (current[dataType.id] ?? []).filter((_, rowIndex) => rowIndex !== index) }))}><Trash2 size={15} /></button>
                  </div>
                ))}
                <div className="mapping-editor-actions">
                  <button className="button button-outline button-small" type="button" disabled={!erpSchemaConnected || !(dataType.source_columns ?? []).length} onClick={() => proposeMappings(dataType)}><Sparkles size={14} /> Proposer les correspondances exactes</button>
                  <button className="button button-outline button-small" type="button" onClick={() => setMappingDrafts((current) => ({ ...current, [dataType.id]: [...(current[dataType.id] ?? []), { source_column: "", target_field: "", value_type: "TEXTE", required: false, transformation: "" }] }))}><Plus size={14} /> Ajouter un mapping</button>
                  <button className="button button-primary button-small" type="button" disabled={savingMappingId !== null} onClick={() => void saveMappings(dataType)}>{savingMappingId === dataType.id ? <LoaderCircle size={14} className="spin" /> : <CheckCircle2 size={14} />}{savingMappingId === dataType.id ? "Enregistrement…" : "Enregistrer les mappings"}</button>
                </div>
                {!(mappingDrafts[dataType.id] ?? []).length && <p className="empty-copy">Aucun mapping. Les colonnes seront conservées telles quelles.</p>}
              </div>
            </section>
          </div>
        </article>
      ))}
      </section>
      ))}
    </section>
  );
}

type AIProviderStatus = {
  configured: boolean;
  key_saved: boolean;
  provider: string;
  source: "configuration" | "environment" | "none";
  model: string;
  base_url: string;
  providers: { provider: string; active: boolean; model: string; base_url: string }[];
};

function AIProviderSettings({ csrfToken }: { csrfToken?: string }) {
  const [status, setStatus] = useState<AIProviderStatus | null>(null);
  const [apiKey, setApiKey] = useState("");
  const [provider, setProvider] = useState("gemini");
  const [model, setModel] = useState("gemini-2.5-flash");
  const [baseUrl, setBaseUrl] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [forbidden, setForbidden] = useState(false);

  const loadStatus = useCallback(async () => {
    try {
      const result = await api<AIProviderStatus>("/api/configuration/ai-provider/");
      setStatus(result);
      if (result.provider) setProvider(result.provider);
      if (result.model) setModel(result.model);
      if (result.base_url) setBaseUrl(result.base_url);
      setForbidden(false);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 403) {
        setForbidden(true);
      } else {
        setError(reason instanceof Error ? reason.message : "Impossible de charger la configuration Gemini.");
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void loadStatus(); }, [loadStatus]);

  const saveKey = async () => {
    setSaving(true);
    setError("");
    setMessage("");
    try {
      const result = await api<AIProviderStatus & { detail: string }>(
        "/api/configuration/ai-provider/",
        { method: "POST", body: JSON.stringify({ provider, api_key: apiKey, model, base_url: baseUrl }) },
        csrfToken,
      );
      setStatus(result);
      setApiKey("");
      setMessage(result.detail);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Impossible d’enregistrer la clé Gemini.");
    } finally {
      setSaving(false);
    }
  };

  const deleteKey = async () => {
    if (!window.confirm(`Supprimer la clé ${provider} enregistrée dans cette configuration ?`)) return;
    setSaving(true);
    setError("");
    setMessage("");
    try {
      const result = await api<AIProviderStatus & { detail: string }>(
        "/api/configuration/ai-provider/",
        { method: "DELETE", body: JSON.stringify({ provider }) },
        csrfToken,
      );
      setStatus(result);
      setMessage(result.detail);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Impossible de supprimer la clé Gemini.");
    } finally {
      setSaving(false);
    }
  };

  if (forbidden || loading) return null;

  return (
    <section className="panel ai-key-config">
      <div className="panel-heading">
        <div><h2><KeyRound size={17} /> Service de collecte intelligente</h2><p>Choisissez un fournisseur IA pour le classement et le contrôle/nettoyage prudent des lignes.</p></div>
        <span className={`ai-key-status ${status?.configured ? "configured" : "missing"}`}>{status?.configured ? "Clé configurée" : "Clé manquante"}</span>
      </div>
      <p className="ai-key-description">
        Fournisseur actif : <code>{status?.provider || "aucun"}</code>. Modèle : <code>{model || "par défaut"}</code>.
        {status?.source === "configuration" ? " La clé enregistrée ici est chiffrée et prioritaire." : ""}
        {status?.source === "environment" ? " Une clé du serveur est déjà active." : ""}
        {" "}Lors d’une analyse IA, les en-têtes et les exemples de lignes sélectionnés sont transmis au fournisseur actif.
      </p>
      <div className="ai-key-actions">
        <label className="ai-key-input">
          <span>Fournisseur IA</span>
          <select value={provider} onChange={(event) => {
            const next = event.target.value;
            setProvider(next);
            setModel(next === "gemini" ? "gemini-2.5-flash" : next === "openai" ? "gpt-4o-mini" : next === "anthropic" ? "claude-3-5-haiku-latest" : next === "azure_openai" ? "gpt-4o-mini" : "gpt-4o-mini");
            if (next === "openai" || next === "gemini") setBaseUrl("");
          }}>
            <option value="gemini">Google Gemini</option>
            <option value="openai">OpenAI</option>
            <option value="anthropic">Anthropic Claude</option>
            <option value="azure_openai">Azure OpenAI</option>
            <option value="openai_compatible">API compatible OpenAI</option>
          </select>
        </label>
        <label className="ai-key-input">
          <span>Modèle</span>
          <input value={model} onChange={(event) => setModel(event.target.value)} placeholder="Nom du modèle" />
        </label>
        {(provider === "azure_openai" || provider === "openai_compatible") && <label className="ai-key-input">
          <span>{provider === "azure_openai" ? "Point de terminaison Azure" : "URL de base OpenAI compatible"}</span>
          <input value={baseUrl} onChange={(event) => setBaseUrl(event.target.value)} placeholder={provider === "azure_openai" ? "https://ressource.openai.azure.com" : "https://api.example.com/v1"} />
        </label>}
        <label className="ai-key-input">
          <span>Nouvelle clé API</span>
          <input
            type="password"
            autoComplete="new-password"
            value={apiKey}
            onChange={(event) => setApiKey(event.target.value)}
            placeholder={status?.key_saved ? "Saisir pour remplacer la clé enregistrée" : "Coller la clé API du fournisseur"}
          />
        </label>
        <button className="button button-primary button-small" type="button" disabled={saving || !apiKey.trim()} onClick={() => void saveKey()}>
          {saving ? <LoaderCircle size={14} className="spin" /> : <CheckCircle2 size={14} />}
          {saving ? "Enregistrement…" : "Enregistrer"}
        </button>
        {status?.key_saved && <button className="button button-outline button-small" type="button" disabled={saving} onClick={() => void deleteKey()}><Trash2 size={14} /> Supprimer la clé</button>}
      </div>
      {(error || message) && <div className={`processing-notice ${error ? "error" : "success"}`}>{error || message}</div>}
    </section>
  );
}
function Administration() {
  return <><section className="admin-summary"><div className="admin-summary-icon"><Users size={20} /></div><div><strong>Gestion des accès</strong><p>Les comptes sont gérés par l'administrateur système Django. Configurez les profils et rôles avant d'ouvrir l'accès.</p></div></section><section className="panel table-panel"><div className="panel-heading admin-heading"><div><h2>Utilisateurs</h2><p>Rôles disponibles et niveaux d'accès</p></div><button className="button button-primary" onClick={() => window.alert("Créez un utilisateur avec la commande createsuperuser de Django, puis attribuez-lui un rôle dans l'administration.")}><Plus size={16} /> Ajouter un utilisateur</button></div><div className="table-scroll"><table><thead><tr><th>RÔLE</th><th>NIVEAU D'ACCÈS</th><th>DÉPARTEMENT</th><th>ÉTAT</th></tr></thead><tbody>{[["ADMIN", "Accès complet", "Tous", "Actif"], ["VALIDATOR", "Validation & configuration", "Selon affectation", "Actif"], ["OPERATOR", "Import & intégration ERP", "Selon affectation", "Actif"], ["VIEWER", "Consultation seule", "Selon affectation", "Actif"]].map((row) => <tr key={row[0]}><td><span className="role-tag"><ShieldCheck size={14} />{row[0]}</span></td><td>{row[1]}</td><td>{row[2]}</td><td><span className="active-state"><i />{row[3]}</span></td></tr>)}</tbody></table></div><div className="rbac-note"><LockKeyhole size={15} /><span>Les permissions sont contrôlées côté serveur. Les rôles effectifs sont configurés dans Django.</span></div></section></>;
}
function LoginPage({ onGoogleLogin, error }: { onGoogleLogin: () => void; error: string }) {
  return (
    <div className="login-page">
      <div className="login-header">
        <div className="login-logo">
          <EtlLogo />
        </div>
        <div className="login-title">
          <h1>ETL BONDY</h1>
          <p className="login-subtitle">EXTRACTION • TRANSFORMATION • CHARGEMENT</p>
          <p className="login-description">Plateforme de collecte et de traitement des données</p>
        </div>
      </div>
      <div className="login-card">
        <h2>Bienvenue</h2>
        <p className="login-intro">Connectez-vous pour accéder à votre espace</p>
        {error && <p className="login-error" role="alert">{error}</p>}
        <button className="login-button" onClick={onGoogleLogin}>
          <img src="https://www.google.com/favicon.ico" alt="Google" className="login-google-icon" />
          <span>Se connecter avec Google</span>
          <ArrowRight size={16} className="login-arrow" />
        </button>
        <p className="login-note">
          <ShieldCheck size={12} className="login-shield" />
          Authentification sécurisée via Google OAuth 2.0
        </p>
      </div>
      <div className="login-footer">
        Accès réservé aux comptes professionnels <strong>@bondy.earth</strong>
      </div>
    </div>
  );
}

export default App;
