# AI理事長（ローカル版）を終了する（裏で動いている API サーバーと画面を止める）
param([int]$ApiPort = 8000, [int]$WebPort = 5173)
$stopped = 0
foreach ($port in $ApiPort, $WebPort) {
    foreach ($c in Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) {
        # uvicorn は親子2つのプロセスで動くので、子を止めたあと親も止める
        $p = Get-CimInstance Win32_Process -Filter "ProcessId=$($c.OwningProcess)"
        Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
        if ($p) {
            $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($p.ParentProcessId)"
            if ($parent -and $parent.CommandLine -match "uvicorn|vite") { Stop-Process -Id $parent.ProcessId -Force -ErrorAction SilentlyContinue }
        }
        $stopped++
    }
}
Add-Type -AssemblyName PresentationFramework
$msg = if ($stopped) { "AI理事長（ローカル版）を終了しました。" } else { "AI理事長（ローカル版）は起動していませんでした。" }
[System.Windows.MessageBox]::Show($msg, "AI理事長") | Out-Null
