# AI理事長を起動する（API サーバーと画面の2つを別のウィンドウで起動し、ブラウザを開く）
$root = $PSScriptRoot

# ポートが待ち受けを始めたか（すでに起動済みなら、もう一度は起動しない）
function Test-Port([int]$port) {
    [bool](Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
}

if (-not (Test-Port 8000)) {
    Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$root'; .\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8000"
}
if (-not (Test-Port 5173)) {
    Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$root\frontend'; npx.cmd vite --host 127.0.0.1 --port 5173"
}

# 2つとも準備ができるまで待ってから、ブラウザを開く（最大60秒）
for ($i = 0; $i -lt 60; $i++) {
    if ((Test-Port 8000) -and (Test-Port 5173)) { break }
    Start-Sleep -Seconds 1
}
if (-not ((Test-Port 8000) -and (Test-Port 5173))) {
    Write-Host "起動できませんでした。開いた黒いウィンドウに出ているエラーを確かめてください。"
    Read-Host "Enter キーで閉じます"
    exit 1
}
Start-Process "http://127.0.0.1:5173/"
