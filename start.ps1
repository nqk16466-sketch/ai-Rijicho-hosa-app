# AI理事長を起動する（API サーバーと画面の2つを、ウィンドウを出さずに裏で起動し、ブラウザを開く）
# デスクトップのショートカットからは start.vbs 経由で呼ばれ、このスクリプトの画面も出ない
param([int]$ApiPort = 8000, [int]$WebPort = 5173, [switch]$NoBrowser)
$root = $PSScriptRoot
# 動作の記録（エラーの確認用）。リポジトリの外に置く
$logs = Join-Path $env:LOCALAPPDATA "ai-rijicho-hosa\logs"
New-Item -ItemType Directory -Force $logs | Out-Null

# ポートが待ち受けを始めたか（すでに起動済みなら、もう一度は起動しない）
# Get-NetTCPConnection は初回に約1秒かかるため、実際につないでみて確かめる
function Test-Port([int]$port) {
    $c = New-Object System.Net.Sockets.TcpClient
    try { return $c.ConnectAsync("127.0.0.1", $port).Wait(300) -and $c.Connected } catch { return $false } finally { $c.Close() }
}

if (-not (Test-Port $ApiPort)) {
    Start-Process -FilePath "$root\.venv\Scripts\python.exe" -WorkingDirectory $root -WindowStyle Hidden `
        -ArgumentList "-m", "uvicorn", "backend.app:app", "--host", "127.0.0.1", "--port", "$ApiPort" `
        -RedirectStandardOutput "$logs\api.log" -RedirectStandardError "$logs\api-error.log"
}
if (-not (Test-Port $WebPort)) {
    Start-Process -FilePath "node.exe" -WorkingDirectory "$root\frontend" -WindowStyle Hidden `
        -ArgumentList "node_modules\vite\bin\vite.js", "--host", "127.0.0.1", "--port", "$WebPort", "--strictPort" `
        -RedirectStandardOutput "$logs\web.log" -RedirectStandardError "$logs\web-error.log"
}

# 2つとも準備ができるまで待ってから、ブラウザを開く（最大約60秒）
for ($i = 0; $i -lt 200; $i++) {
    if ((Test-Port $ApiPort) -and (Test-Port $WebPort)) { break }
    Start-Sleep -Milliseconds 300
}
if (-not ((Test-Port $ApiPort) -and (Test-Port $WebPort))) {
    Add-Type -AssemblyName PresentationFramework
    [System.Windows.MessageBox]::Show("起動できませんでした。`n次のフォルダーの記録（.log）にエラーが出ていないか確かめてください。`n$logs", "AI理事長") | Out-Null
    exit 1
}
if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$WebPort/" }
