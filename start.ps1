# AI理事長補佐を起動する（API サーバーと画面の2つを別のウィンドウで起動し、ブラウザを開く）
$root = $PSScriptRoot
Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$root'; .\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8000"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$root\frontend'; npx vite --host 127.0.0.1 --port 5173"
Start-Sleep -Seconds 4
Start-Process "http://127.0.0.1:5173/"
