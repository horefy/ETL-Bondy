@echo off
cd /d "D:\Check'ERP\backend"
start /B .\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
timeout /t 3 >nul
cd /d "D:\Check'ERP\frontend"
start /B npm run dev
echo Serveurs demarres sur http://127.0.0.1:8000 (backend) et http://127.0.0.1:5173 (frontend)