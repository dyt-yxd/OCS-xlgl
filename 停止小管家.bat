@echo off
chcp 65001 >nul
title OCS 小管家
set "ROOT=%~dp0"
echo 正在停止 OCS 小管家...

powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='SilentlyContinue'; $root='%ROOT%'; $ports=@(8765,8766,8770,8060); function Get-ListenPids { $ids=@(); foreach($l in @(netstat -ano | Select-String 'LISTENING')){ $p=($l.ToString().Trim() -split '\s+'); if($p.Length -ge 5 -and $p[3] -eq 'LISTENING' -and $p[-1] -match '^\d+$'){ $lp=$p[1]; foreach($pt in $ports){ if($lp -match (':'+$pt+'$')){ $ids+=[int]$p[-1] } } } }; return $ids }; $tok=''; foreach($d in @('src','程序','答题系统')){ $f=Join-Path $root ($d+'\.relay.token'); if((Test-Path -LiteralPath $f) -and -not $tok){ $tok=((Get-Content -LiteralPath $f -Raw) -replace '\s','') } }; if($tok){ try { Invoke-WebRequest -UseBasicParsing -Method Post -Uri 'http://127.0.0.1:8765/shutdown' -Headers @{'X-OCS-Token'=$tok} -ContentType 'application/json' -Body '{}' -TimeoutSec 3 | Out-Null } catch {}; Start-Sleep -Seconds 2 }; $procs=Get-CimInstance Win32_Process; foreach($p in $procs){ if($p.ProcessId -eq $PID){ continue }; $cl=$p.CommandLine; if($p.Name -eq 'tikuAdapter.exe' -or ($cl -and $cl -match 'install_wizard\.py|panel_server\.py')){ Stop-Process -Id $p.ProcessId -Force } }; foreach($procId in @(Get-ListenPids)){ Stop-Process -Id $procId -Force }; Start-Sleep -Milliseconds 700; if(@(Get-ListenPids).Count -gt 0){ exit 1 } else { exit 0 }"
if errorlevel 1 (
  echo.
  echo 有进程没停掉，可能被安全软件拦了：请重跑一次本脚本，或重启电脑。
) else (
  echo.
  echo OCS 小管家已停止（8765 / 8770 / 8060 均无进程监听）。
)
echo.
pause