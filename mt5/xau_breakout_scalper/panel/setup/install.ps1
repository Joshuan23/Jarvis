# XauBot one-step installer for a fresh Windows cloud server (VPS).
#
# Paste this into PowerShell ("Run as administrator") on the VPS, through the
# Windows App / Remote Desktop app on your phone:
#
#   irm https://raw.githubusercontent.com/Joshuan23/Jarvis/claude/upbeat-albattani-dycyfa/mt5/xau_breakout_scalper/panel/setup/install.ps1 | iex
#
# It installs Python, MetaTrader 5 (portable, in C:\MT5Bot), compiles the EA,
# installs the phone panel (C:\XauBot), starts it at every logon, and connects it
# to your phone privately with Tailscale. Safe to run again: it skips finished steps
# and keeps your panel password.
#
# Optional overrides, set before running:  $env:XB_BRANCH = 'master'

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'          # much faster downloads in Windows PowerShell 5.1
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Say([string]$t)  { Write-Host ""; Write-Host "==> $t" -ForegroundColor Cyan }
function Ok([string]$t)   { Write-Host "    $t" -ForegroundColor Green }
function Warn([string]$t) { Write-Host "    $t" -ForegroundColor Yellow }
function Get-File([string]$url, [string]$out) { Invoke-WebRequest -Uri $url -OutFile $out -UseBasicParsing }

function Read-Secret([string]$prompt) {
    $s = Read-Host $prompt -AsSecureString
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}

function Read-Utf16OrUtf8([string]$path) {
    if (-not (Test-Path $path)) { return "" }
    $bytes = [IO.File]::ReadAllBytes($path)
    if ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE) { return [Text.Encoding]::Unicode.GetString($bytes, 2, $bytes.Length - 2) }
    if ($bytes.Length -ge 2 -and $bytes[1] -eq 0) { return [Text.Encoding]::Unicode.GetString($bytes) }
    return [Text.Encoding]::UTF8.GetString($bytes)
}

function Find-Url([string]$text) {
    $m = [regex]::Match($text, 'https://login\.tailscale\.com/\S+')
    if ($m.Success) { return $m.Value.TrimEnd('.', ',', ')') }
    return $null
}

function Install-XauBot {
    $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Please open PowerShell with 'Run as administrator' and paste the command again."
    }

    $Branch  = if ($env:XB_BRANCH) { $env:XB_BRANCH } else { 'claude/upbeat-albattani-dycyfa' }
    $AppDir  = 'C:\XauBot'
    $TermDir = 'C:\MT5Bot'
    $Port    = 8710
    $tmp     = Join-Path $env:TEMP 'xaubot-setup'
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null

    Write-Host ""
    Write-Host "XauBot installer: about 10 minutes. Keep this window open." -ForegroundColor White

    # ------------------------------------------------------------------ 1. questions first
    Say "Step 1 of 8: a few questions"
    $envFile = Join-Path $AppDir 'panel\.env'
    $panelPw = $null
    if (Test-Path $envFile) {
        Ok "Panel password already set (keeping it). Delete $envFile to choose a new one."
    } else {
        Write-Host "    Choose the PANEL password: what you will type on your phone to open the bot."
        Write-Host "    At least 12 characters. NOT your broker password. Don't use the ' character."
        while ($true) {
            $p1 = Read-Secret "    Panel password"
            $p2 = Read-Secret "    Type it again"
            if ($p1.Length -lt 12) { Warn "Too short, use at least 12 characters."; continue }
            if ($p1.Contains("'")) { Warn "Please don't use the ' character."; continue }
            if ($p1 -ne $p2) { Warn "The two passwords don't match."; continue }
            $panelPw = $p1
            break
        }
    }

    $mt5Url = 'https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe'
    if (-not (Test-Path "$TermDir\terminal64.exe")) {
        Write-Host ""
        Write-Host "    MetaTrader 5: press Enter for the standard version (works with most brokers),"
        Write-Host "    or paste your broker's MT5 download link (the .exe link on their website)."
        $u = (Read-Host "    Broker MT5 link (optional)").Trim()
        if ($u) {
            if ($u -notmatch '^https://\S+\.exe$') { throw "That doesn't look like an https link to an .exe file." }
            $mt5Url = $u
        }
    }

    $wantAutologon = (Read-Host "`n    Restart the bot automatically after the server reboots? This stores your Windows password with Sysinternals Autologon. (y/n)").Trim().ToLower() -eq 'y'
    $winPw = $null
    if ($wantAutologon) { $winPw = Read-Secret "    Windows password of $env:USERNAME (the one you log in to this server with)" }

    # ------------------------------------------------------------------ 2. Python
    Say "Step 2 of 8: Python"
    $py = 'C:\Program Files\Python312\python.exe'
    if (Test-Path $py) { Ok "Already installed." } else {
        Get-File 'https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe' "$tmp\python-setup.exe"
        Start-Process "$tmp\python-setup.exe" -ArgumentList '/quiet InstallAllUsers=1 PrependPath=1 Include_test=0' -Wait
        if (-not (Test-Path $py)) { throw "Python did not install. Run $tmp\python-setup.exe by hand, then run this installer again." }
        Ok "Installed."
    }

    # ------------------------------------------------------------------ 3. XauBot files
    Say "Step 3 of 8: download XauBot ($Branch)"
    $zip = "$tmp\xaubot.zip"
    Get-File "https://github.com/Joshuan23/Jarvis/archive/refs/heads/$Branch.zip" $zip
    $ex = "$tmp\src"
    if (Test-Path $ex) { Remove-Item $ex -Recurse -Force }
    Expand-Archive -Path $zip -DestinationPath $ex -Force
    $root = Get-ChildItem $ex -Directory | Select-Object -First 1
    $src = Join-Path $root.FullName 'mt5\xau_breakout_scalper'
    if (-not (Test-Path $src)) { throw "Download looks wrong: $src is missing." }
    New-Item -ItemType Directory -Force -Path $AppDir | Out-Null
    & robocopy.exe $src $AppDir /E /XF .env /XD .venv /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Copying files to $AppDir failed (robocopy $LASTEXITCODE)." }
    Ok "Files in $AppDir"

    # ------------------------------------------------------------------ 4. MetaTrader 5 (portable copy)
    Say "Step 4 of 8: MetaTrader 5"
    if (Test-Path "$TermDir\terminal64.exe") { Ok "Already in $TermDir" } else {
        $before = @(Get-ChildItem 'C:\Program Files\*\terminal64.exe' -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
        Get-File $mt5Url "$tmp\mt5setup.exe"
        Write-Host "    Installing (a few minutes; an MT5 window may open, leave it)..."
        Start-Process "$tmp\mt5setup.exe" -ArgumentList '/auto' -Wait
        # the web installer may keep downloading after it returns: wait for a NEW terminal64.exe
        $deadline = (Get-Date).AddMinutes(10)
        $inst = $null
        while (-not $inst -and (Get-Date) -lt $deadline) {
            $inst = Get-ChildItem 'C:\Program Files\*\terminal64.exe' -ErrorAction SilentlyContinue |
                    Where-Object { $before -notcontains $_.FullName } | Sort-Object LastWriteTime -Descending | Select-Object -First 1
            if (-not $inst) { Start-Sleep -Seconds 5 }
        }
        if (-not $inst -and $before.Count -gt 0) {   # reinstalled over an existing copy
            $inst = Get-ChildItem 'C:\Program Files\*\terminal64.exe' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
        }
        if (-not $inst) { throw "MT5 did not install. Run $tmp\mt5setup.exe by hand, then run this installer again." }
        while (Get-Process -Name mt5setup -ErrorAction SilentlyContinue) { Start-Sleep -Seconds 3 }
        Start-Sleep -Seconds 10
        Get-Process terminal64, metaeditor64 -ErrorAction SilentlyContinue | Stop-Process -Force
        Start-Sleep -Seconds 3
        & robocopy.exe $inst.DirectoryName $TermDir /E /NFL /NDL /NJH /NJS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "Copying MT5 to $TermDir failed." }
        Ok "Portable copy in $TermDir (from $($inst.DirectoryName))"
    }

    # ------------------------------------------------------------------ 5. EA: data folder + compile
    Say "Step 5 of 8: install and compile the bot (EA)"
    if (-not (Test-Path "$TermDir\MQL5\Experts")) {
        $p = Start-Process "$TermDir\terminal64.exe" -ArgumentList '/portable' -PassThru
        Start-Sleep -Seconds 25
        try { [void]$p.CloseMainWindow() } catch { }
        Start-Sleep -Seconds 8
        if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
    }
    foreach ($d in 'MQL5\Experts', 'MQL5\Presets', 'MQL5\Scripts') { New-Item -ItemType Directory -Force -Path (Join-Path $TermDir $d) | Out-Null }
    Copy-Item "$AppDir\Experts\XauBreakoutScalper.mq5" "$TermDir\MQL5\Experts\" -Force
    Copy-Item "$AppDir\Scripts\MakeSpreadStressSymbol.mq5" "$TermDir\MQL5\Scripts\" -Force
    Copy-Item "$AppDir\Presets\*.set" "$TermDir\MQL5\Presets\" -Force
    $ex5 = "$TermDir\MQL5\Experts\XauBreakoutScalper.ex5"
    if (Test-Path $ex5) { Remove-Item $ex5 -Force }
    $log = "$TermDir\compile.log"
    if (Test-Path $log) { Remove-Item $log -Force }
    $compileArgs = "/portable /compile:`"$TermDir\MQL5\Experts\XauBreakoutScalper.mq5`" /inc:`"$TermDir\MQL5`" /log:`"$log`""
    Start-Process "$TermDir\metaeditor64.exe" -ArgumentList $compileArgs -Wait
    $result = Read-Utf16OrUtf8 $log
    if (-not (Test-Path $ex5)) {
        Write-Host $result
        throw "The EA did not compile. Send the lines above (or $log) to Claude to fix."
    }
    $summary = ($result -split "`n" | Where-Object { $_ -match 'error|warning' } | Select-Object -Last 1)
    Ok "Compiled. $summary"

    # ------------------------------------------------------------------ 6. panel
    Say "Step 6 of 8: phone panel"
    if ($panelPw) {
        $text = "# Written by install.ps1`r`nPANEL_PASSWORD='$panelPw'`r`nMT5_TERMINAL_DIR=$TermDir`r`nPANEL_PORT=$Port`r`n"
        [IO.File]::WriteAllText($envFile, $text, (New-Object Text.UTF8Encoding($false)))
        & icacls.exe $envFile /inheritance:r /grant:r "$($env:USERNAME):F" "SYSTEM:F" "Administrators:F" | Out-Null
    }
    $venvPy = "$AppDir\panel\.venv\Scripts\python.exe"
    if (-not (Test-Path $venvPy)) { & $py -m venv "$AppDir\panel\.venv"; if ($LASTEXITCODE -ne 0) { throw "Creating the Python environment failed." } }
    & $venvPy -m pip install --disable-pip-version-check -q -r "$AppDir\panel\requirements.txt"
    if ($LASTEXITCODE -ne 0) { throw "Installing the panel's Python packages failed." }

    $user = "$env:USERDOMAIN\$env:USERNAME"
    $action   = New-ScheduledTaskAction -Execute "$AppDir\panel\start_panel.bat" -WorkingDirectory "$AppDir\panel"
    $trigger  = New-ScheduledTaskTrigger -AtLogOn -User $user
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName 'XauBot panel' -Action $action -Trigger $trigger -Settings $settings -RunLevel Limited -Force | Out-Null
    Start-ScheduledTask -TaskName 'XauBot panel'
    $up = $false
    for ($i = 0; $i -lt 40 -and -not $up; $i++) {
        Start-Sleep -Seconds 2
        try { Invoke-WebRequest "http://127.0.0.1:$Port/api/session" -UseBasicParsing -TimeoutSec 3 | Out-Null; $up = $true } catch { }
    }
    if (-not $up) { throw "The panel did not start. Look at the 'XauBot panel' window for the error." }
    Ok "Running on this server (port $Port, local only). It starts again at every logon."

    # ------------------------------------------------------------------ 7. Tailscale
    Say "Step 7 of 8: Tailscale (private, encrypted link to your phone)"
    $ts = 'C:\Program Files\Tailscale\tailscale.exe'
    if (-not (Test-Path $ts)) {
        try {
            Get-File 'https://pkgs.tailscale.com/stable/tailscale-setup-latest-amd64.msi' "$tmp\tailscale.msi"
            Start-Process msiexec.exe -ArgumentList "/i `"$tmp\tailscale.msi`" /quiet /norestart" -Wait
        } catch {
            Get-File 'https://pkgs.tailscale.com/stable/tailscale-setup-latest.exe' "$tmp\tailscale-setup.exe"
            Start-Process "$tmp\tailscale-setup.exe" -ArgumentList '/quiet' -Wait
        }
        Start-Sleep -Seconds 5
        if (-not (Test-Path $ts)) { throw "Tailscale did not install. Install it from tailscale.com/download, then run this installer again." }
    }
    function Get-TsState {
        # Windows PowerShell turns redirected stderr into errors; don't let that stop the script here
        $old = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $j = (& $ts status --json 2>$null | Out-String)
            if ($j.Trim()) { return ($j | ConvertFrom-Json) }
        } catch { } finally { $ErrorActionPreference = $old }
        return $null
    }
    $st = Get-TsState
    if (-not $st -or $st.BackendState -ne 'Running') {
        Write-Host "    Sign in to Tailscale with the SAME account you use (or will use) in the Tailscale app on your phone."
        Write-Host "    A browser window opens on this server. Sign in there."
        $out = "$tmp\ts-up.txt"
        if (Test-Path $out) { Remove-Item $out -Force }
        $proc = Start-Process $ts -ArgumentList 'up --unattended' -RedirectStandardError $out -RedirectStandardOutput "$out.o" -PassThru -NoNewWindow
        $opened = $false
        $deadline = (Get-Date).AddMinutes(10)
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 3
            $st = Get-TsState
            if ($st -and $st.BackendState -eq 'Running') { break }
            $url = Find-Url ((Read-Utf16OrUtf8 $out) + (Read-Utf16OrUtf8 "$out.o"))
            if ($url -and -not $opened) { Write-Host "    Sign-in link: $url"; Start-Process $url; $opened = $true }
        }
        if (-not $st -or $st.BackendState -ne 'Running') { throw "Tailscale sign-in did not finish. Run the installer again to retry." }
    }
    Ok "Tailscale connected."

    # HTTPS address for the phone. The first time, Tailscale may ask you to enable HTTPS / Serve for your account.
    $served = $false
    $deadline = (Get-Date).AddMinutes(8)
    $openedServe = $false
    while (-not $served -and (Get-Date) -lt $deadline) {
        $out = "$tmp\ts-serve.txt"
        $proc = Start-Process $ts -ArgumentList "serve --bg $Port" -RedirectStandardError $out -RedirectStandardOutput "$out.o" -PassThru -NoNewWindow
        if ($proc.WaitForExit(20000) -and $proc.ExitCode -eq 0) { $served = $true; break }
        if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
        $url = Find-Url ((Read-Utf16OrUtf8 $out) + (Read-Utf16OrUtf8 "$out.o"))
        if ($url -and -not $openedServe) {
            Write-Host "    Tailscale asks you to allow HTTPS for your account. A browser window opens: click Enable."
            Start-Process $url
            $openedServe = $true
        }
        Start-Sleep -Seconds 10
    }
    if (-not $served) { throw "Could not publish the panel on Tailscale. In a new PowerShell window run:  tailscale serve --bg $Port" }
    $dns = (Get-TsState).Self.DNSName.TrimEnd('.')
    $phoneUrl = "https://$dns/"

    # ------------------------------------------------------------------ 8. optional autologon
    Say "Step 8 of 8: start after reboot"
    if ($wantAutologon -and $winPw) {
        Get-File 'https://live.sysinternals.com/Autologon64.exe' "$tmp\Autologon64.exe"
        Start-Process "$tmp\Autologon64.exe" -ArgumentList @($env:USERNAME, $env:USERDOMAIN, "`"$winPw`"", '/accepteula') -Wait -WindowStyle Hidden
        $winPw = $null
        Ok "Automatic logon enabled: after a reboot the bot starts by itself (if you tick 'Remember' in the panel)."
    } else {
        Warn "Skipped. After a server reboot, log in once with the Windows App to start the panel."
    }

    Write-Host ""
    Write-Host "==============================================================" -ForegroundColor Green
    Write-Host " DONE. On your phone:" -ForegroundColor Green
    Write-Host "   1. Install the Tailscale app and sign in with the same account." -ForegroundColor Green
    Write-Host "   2. Open:  $phoneUrl" -ForegroundColor Green
    Write-Host "   3. Log in with your panel password, then Add to Home Screen." -ForegroundColor Green
    Write-Host ""
    Write-Host " Leave this server signed in: close the Windows App instead of" -ForegroundColor Green
    Write-Host " choosing 'Sign out', so MT5 keeps running." -ForegroundColor Green
    Write-Host "==============================================================" -ForegroundColor Green
    Set-Content -Path "$AppDir\PHONE_ADDRESS.txt" -Value $phoneUrl
}

try {
    Install-XauBot
} catch {
    Write-Host ""
    Write-Host "SETUP STOPPED: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Fix the problem above and paste the same command again; finished steps are skipped." -ForegroundColor Red
}
