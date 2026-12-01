# ETL Bondy — plateforme de données

Plateforme web en français pour collecter, transformer, vérifier et centraliser les données des départements Mangrove (Bleue) et Reboisement (Green), puis suivre leur intégration vers l'ERP Bondy.

## Technologies

- Frontend : React, TypeScript et Vite (`frontend/`)
- Backend : Django REST Framework (`backend/`)
- Base de données : Django ORM et migrations ; SQLite local ou MySQL.

## Initialiser la base MySQL avec Django

**Django crée les tables et leurs relations avec `manage.py migrate`.** Le serveur MySQL et la base vide `bondy_erp` doivent toutefois déjà exister. Une migration Django crée les tables dans une base ; elle ne crée pas l'instance du serveur MySQL.

### 1. Créer la base et l'utilisateur MySQL

Démarrer MySQL, puis exécuter ces commandes dans MySQL Workbench ou le client `mysql`. Remplacer le mot de passe par une valeur forte :

```sql
CREATE DATABASE bondy_erp CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'bondy_user'@'localhost' IDENTIFIED BY 'REMPLACER_PAR_UN_MOT_DE_PASSE_FORT';
GRANT ALL PRIVILEGES ON bondy_erp.* TO 'bondy_user'@'localhost';
```

Exécuter ces commandes avec un compte administrateur MySQL. Si l'utilisateur existe déjà, ne rejoue pas `CREATE USER` : exécute seulement le `GRANT`.

### 2. Configurer Django pour MySQL

Dans PowerShell, depuis la racine du projet :

```powershell
cd backend
Copy-Item .env.example .env
# Modifier MYSQL_PASSWORD dans .env avec le mot de passe choisi
```

Le backend charge automatiquement `backend/.env`. Ce fichier contient des identifiants et ne doit pas être ajouté au contrôle de versions.

### 3. Installer et créer les tables

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python manage.py migrate
```

`migrate` crée les tables Django standard ainsi que les 16 tables du diagramme, avec leurs champs, UUID, clés étrangères, unicités et contraintes de valeurs énumérées. La migration applicative complète est `imports_app.0002_datatype_googleaccount_portaluser_erpsend_and_more`; `0003` aligne les choix et contraintes sur les valeurs du diagramme. Pour les évolutions futures des modèles, utiliser `python manage.py makemigrations`, puis `python manage.py migrate`. Vérifier l'état avec `python manage.py showmigrations imports_app`.

Si MySQL répond `Access denied ... to database 'bondy_erp'` (erreur 1044), la migration n'a pas encore pu créer les tables : connecte-toi comme administrateur MySQL, accorde les droits au compte applicatif avec `GRANT ALL PRIVILEGES ON bondy_erp.* TO 'bondy_user'@'localhost';`, puis relance `python manage.py migrate`.

Les modèles du diagramme se trouvent dans `backend/imports_app/domain_models.py` et sont gérés par les migrations Django. SQLite reste le réglage par défaut si `backend/.env` n'est pas configuré pour MySQL.

Les sessions collectées sont reliées aux tables métier `SYNCHRONISATION`, `IMPORT`, `LIGNE_IMPORT`, `TRAITEMENT`, `DONNEE_NORMALISEE`, `CONTROLE` et `VALIDATION`. L'intégration ERP reste désactivée tant que son connecteur et ses paramètres de sécurité ne sont pas configurés.

## Connexion Google Workspace

La page de connexion utilise OAuth 2.0 côté Django. Seules les adresses vérifiées du domaine `@bondy.earth` sont acceptées ; le paramètre Google `hd` n'est qu'un filtre d'affichage, et le domaine est revérifié côté serveur avant de créer la session.

1. Dans Google Cloud Console, configure un client OAuth de type **Application Web**, active les API Google Drive, Google Sheets et Gmail, puis ajoute `http://127.0.0.1:8000/api/auth/google/callback/` aux URI de redirection autorisées. Pour Google Workspace, limite l'application aux utilisateurs de l'organisation si cette option est disponible.
2. Renseigne `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` et `FRONTEND_PUBLIC_URL` dans `backend/.env`. En local, l'URI de callback doit être exactement `http://127.0.0.1:8000/api/auth/google/callback/` ; elle doit correspondre à celle enregistrée dans Google Cloud Console.
3. Crée d'abord le compte Django du responsable avec son adresse `@bondy.earth`, puis donne-lui le rôle **staff** dans Django pour lui attribuer le rôle `ADMIN`. Les comptes Bondy ordinaires reçoivent le rôle de consultation (`LECTEUR`) par défaut ; dans Django Admin (`/admin/`), un administrateur peut modifier le profil Bondy et attribuer `OPERATEUR` ou `VALIDATEUR` pour autoriser les collectes. Le rôle est relu depuis le profil en base à chaque requête : il n'est pas nécessaire de se reconnecter après son changement.
4. Démarre Django et Vite avec les adresses de développement (`127.0.0.1:8000` et `127.0.0.1:5173`), puis connecte-toi au portail avec le compte Bondy. Dans **Traitement**, utilise **Autoriser / lier Google** et accepte les accès en lecture seule à Drive, Sheets et Gmail. Cette opération enregistre les jetons sur le compte Google correspondant à l'adresse connectée ; le retour Google doit utiliser la même adresse.
5. Dans **Configuration**, un administrateur peut enregistrer plusieurs fournisseurs IA — Google Gemini, OpenAI, Anthropic Claude, Azure OpenAI ou une API compatible OpenAI — avec leur clé, leur modèle et, pour Azure/OpenAI-compatible, leur adresse de service. Chaque clé est chiffrée en base et n'est jamais renvoyée à l'interface ; le fournisseur enregistré devient actif. `GEMINI_API_KEY` dans `backend/.env` reste utilisable comme solution de repli Gemini. Les données d'exemple envoyées au fournisseur sont indiquées dans l'interface. La collecte Google Drive/Sheets elle-même continue d'utiliser OAuth et les autorisations du compte Google connecté. Configure ensuite les **Types de données**, leurs **Mappings de champ** et leurs **Règles de contrôle**. Dans **Traitement > Sources Google**, associe chaque source et onglet Excel/Google Sheets au type de données correspondant et renseigne sa ligne d'en-tête ainsi que sa fréquence.
6. Pour l'automatisation planifiée des sources configurées, renseigne `ERP_API_BASE_URL`, `ERP_API_TOKEN` et, facultativement, `ERP_API_TECHNICIAN` dans `backend/.env` (ne partage pas et ne versionne pas les secrets). Le code du type de données doit être le code de formulaire ERP pris en charge et sa table cible doit correspondre au schéma ERP. La tâche planifiée lit les sources Google configurées sans passer par Gemini, applique les mappings et contrôles Django, puis envoie automatiquement les lignes validées à l'ERP. Gemini (`GEMINI_API_KEY`) reste facultatif pour la découverte/classification assistée des fichiers non configurés dans l'écran Traitement.

Après traitement, les doublons exacts et les avertissements de règles sont marqués « À vérifier » et les erreurs bloquantes « Rejetée ». Ces lignes ne sont jamais envoyées automatiquement à l'ERP ; elles restent dans l'ETL pour correction ou vérification. Seules les lignes sans anomalie et validées par les mappings et règles sont intégrées automatiquement. Les fichiers d'origine sur Google Drive ne sont pas modifiés.

Les valeurs présentes dans des colonnes sans en-tête ne bloquent plus la lecture du classeur : elles sont conservées dans les données brutes sous un nom technique (`__unmapped_column_N`). Elles restent à vérifier tant qu'aucun mapping explicite n'est configuré pour ces colonnes.

Pour les Google Sheets dont la première ligne contient seulement des titres de groupes et dont la deuxième ligne contient des en-têtes complets, l'ETL détecte cette deuxième ligne comme en-tête, met à jour la ligne configurée pour l'onglet et n'importe pas cette ligne comme une donnée.

Le sélecteur « Espace de travail » sépare les données Bleue (Mangrove) et Green (Reboisement) dans le tableau de bord, les importations, l'intégration ERP, la configuration et le traitement. Les compteurs, sessions, journaux, types métier, mappings, règles et classifications affichés ou utilisés sont ceux du département actif ; aucun résumé ne mélange les deux espaces. Le catalogue des dossiers Drive reste partagé comme source, mais les fichiers sélectionnés sont collectés et traités dans l'espace actif.

L'application est présentée sous le nom **ETL Bondy**. Son logo reprend un pipeline en trois étapes — extraction, transformation et chargement — et est utilisé dans la navigation, la page de connexion et le favicon.
7. Dans **Importations**, actualise la liste des dossiers Google Drive, coche les dossiers à analyser puis clique sur **Analyser dans Traitement**. Les fichiers Excel/CSV et Google Sheets des dossiers sélectionnés et de leurs sous-dossiers sont envoyés à la page **Traitement** ; l'analyse automatique y est limitée à cette sélection. Sans sélection de dossier, Traitement conserve sa découverte générale des fichiers Drive/Sheets et des pièces jointes Excel/CSV Gmail provenant d'adresses `@bondy.earth`. Gemini classe les nouveaux fichiers, importe ceux ayant une confiance d'au moins 85 %, propose un nettoyage prudent puis les contrôles Django s'appliquent. Les fichiers Drive détenus hors de Bondy sont ignorés ; les fichiers non classés restent à examiner manuellement. Les dépôts de fichiers locaux restent refusés.

Pour activer l'exécution sans intervention humaine sous Windows, crée une tâche dans le Planificateur de tâches avec le programme `backend\.venv\Scripts\python.exe`, l'argument `manage.py sync_google_sources` et le dossier de démarrage `backend`. Configure la tâche pour se répéter toutes les 5 minutes ; les sources ne sont relues qu'à l'échéance de leur fréquence configurée. La commande collecte les sources Google actives avec leurs onglets et types configurés, applique les mappings et contrôles, puis envoie à l'ERP les lignes validées. Les erreurs de collecte, de mapping ou de connexion ERP sont journalisées et signalées comme échec de la tâche ; les lignes non intégrées restent réessayables. Vérifie que le compte ETL dispose d'un utilisateur actif, que les sources/mappings/formulaires ERP sont configurés et que l'ERP est joignable. Relance le backend après toute modification de `.env`.

Les nouveaux comptes autorisés reçoivent le rôle de consultation par défaut ; un compte désactivé dans Django ne peut pas se connecter. Les jetons Google sont chiffrés avec Fernet à partir de `DJANGO_SECRET_KEY` (les anciennes valeurs Base64 sont relues puis rechiffrées lors de leur utilisation). Il faut conserver une clé Django stable et forte ; ne jamais enregistrer les identifiants OAuth ou la clé dans le dépôt. En production, utiliser HTTPS. La collecte Google fonctionne avec les seules autorisations de lecture. Gemini est utilisé uniquement pour classifier les fichiers et proposer des corrections à confiance élevée ; les règles de contrôle côté Django restent la validation faisant autorité.

## Démarrage en local

Pour un démarrage local rapide avec SQLite, dans un premier terminal :

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Dans un second terminal :

```powershell
cd frontend
npm install
npm run dev
```

Ouvrir `http://127.0.0.1:5173`. Connectez-vous au portail pour utiliser ses API avec votre session Django. Les endpoints ERP `/queue/` et `/queue/acknowledge/` utilisent à la place le jeton Bearer `ERP_PULL_API_TOKEN`, destiné au serveur ERP.

## API initiale

- `GET /api/dashboard/`
- `GET /api/sessions/`, `GET /api/sessions/{id}/rows/`
- `POST /api/sessions/upload/` (`file`, `department`)
- `POST /api/sessions/sync/`
- `GET /api/rows/`, `PATCH /api/rows/{id}/`
- `GET /api/logs/`
- `POST /api/erp/mangrove/` et `POST /api/erp/reforestation/`
- `GET /api/erp/{mangrove|reforestation}/queue/` (lecture ERP ligne par ligne)
- `POST /api/erp/{mangrove|reforestation}/queue/acknowledge/` (confirmation après insertion ERP)

## Connecteurs externes

L'ERP peut récupérer les lignes depuis l'ETL une par une. Configure une clé longue et aléatoire `ERP_PULL_API_TOKEN` dans `backend/.env`, puis redémarre Django. L'ERP appelle `GET /api/erp/reforestation/queue/` pour l'espace Green ou `GET /api/erp/mangrove/queue/` pour l'espace Bleu avec l'en-tête `Authorization: Bearer <ERP_PULL_API_TOKEN>`. En production, expose l'ETL uniquement en HTTPS.

L'ETL choisit automatiquement la prochaine ligne validée de l'espace demandé, selon l'ordre d'intégration défini dans Django Admin. La réponse contient `target_table` (table à insérer), `data_type`, `data` (ligne normalisée), `row_id`, `source` et `idempotency_key`. Seules les lignes validées, de types actifs, non exclues de l'ERP et destinées à l'espace demandé sont proposées. Si aucune ligne n'est disponible, la réponse est `{"available": false}`. Tant que la ligne n'est pas confirmée, les requêtes suivantes renvoient la même ligne ; l'ERP doit utiliser `idempotency_key` pour éviter un doublon en cas de reprise.

Après insertion réussie dans l'ERP, confirmer la ligne avec `POST /api/erp/{mangrove|reforestation}/queue/acknowledge/` et le même jeton Bearer. Corps JSON :

```json
{
  "row_id": 123,
  "erp_id": "identifiant-cree-dans-erp"
}
```

La confirmation marque la ligne intégrée et l'ajoute au journal ERP. La confirmation répétée est idempotente. Ne confirmer qu'après l'insertion réussie dans l'ERP ; sinon la ligne reste disponible pour un nouvel essai. L'API est implémentée dans `backend/imports_app/erp_api.py`.

Pour l'envoi automatique ETL→ERP, renseigner `ERP_API_BASE_URL` avec l'URL de l'ERP, `ERP_API_TOKEN` avec la même valeur que `ETL_API_KEY` dans l'ERP, puis `ERP_API_TECHNICIAN` (facultatif, par défaut `ETL`). Les lignes validées sont envoyées à `/api/erp-api/ingest` avec la clé `X-API-Key`. Dans Django Admin, le code du type de données doit être l'identifiant de formulaire ERP pris en charge (par exemple `agro_plantations` ou `mangro_plantations`) ; le département du type sépare les flux Green et Mangrove et sa table cible reste enregistrée dans le journal ETL. Une réponse ERP indiquant une erreur métier laisse la ligne non intégrée pour correction ou nouvelle tentative.

Le tableau de bord affiche des données d'exemple lorsque l'API n'est pas disponible ; l'indicateur « Mode aperçu » le signale. Pour un déploiement, définir `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=0`, les hôtes autorisés et une configuration CORS explicite.
