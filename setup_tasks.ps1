# Script di configurazione criteri di audit Windows, log USB e Task Scheduler.
# Eseguire da PowerShell come Amministratore.
#
# Uso:
#   .\setup_tasks.ps1                 installazione permanente
#   .\setup_tasks.ps1 -TrialDays 7    installazione di prova (scade dopo 7 giorni)
#   .\setup_tasks.ps1 -Uninstall      rimuove attivita, regole firewall e criteri audit

param(
    [int]$TrialDays = 0,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$BaseDir = Split-Path -Parent $MyInvocation.MyCommand.Path

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "Eseguire questo script da PowerShell come Amministratore."
    exit 1
}

if ($TrialDays -lt 0 -or $TrialDays -gt 3650) {
    Write-Error "TrialDays non valido: usare un numero di giorni tra 1 e 3650 (0 = permanente)."
    exit 1
}

$LogDir = Join-Path $env:ProgramData "HostSOC"
$LogFile = Join-Path $LogDir "setup_tasks.log"
try {
    if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }
} catch {}
function Write-SocLog([string]$Message) {
    try { Add-Content -Path $LogFile -Value ("$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') | " + $Message) -Encoding UTF8 } catch {}
}

$AuditPolicies = @(
    @{ Guid = "{0CCE9215-69AE-11D9-BED3-505054503030}"; Mode = "failure" },
    @{ Guid = "{0CCE923F-69AE-11D9-BED3-505054503030}"; Mode = "failure" },
    @{ Guid = "{0CCE9248-69AE-11D9-BED3-505054503030}"; Mode = "success" }
)
$UsbLog = "Microsoft-Windows-DriverFrameworks-UserMode/Operational"
$SocTasks = @(
    "HostSOC_Control", "HostSOC_Intrusion", "HostSOC_Unlock", "HostSOC_Lock",
    "HostSOC_Boot", "HostSOC_Power", "HostSOC_USB", "HostSOC_TrialExpiry"
)

function Remove-SocTaskByName([string]$Name) {
    $t = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
    if ($t) {
        try {
            Unregister-ScheduledTask -TaskName $Name -Confirm:$false -ErrorAction Stop
            Write-Host "[OK] Task rimosso: $Name"
            Write-SocLog "Task rimosso: $Name"
        } catch {
            Write-Warning "Rimozione task $Name fallita: $($_.Exception.Message)"
            Write-SocLog "ERRORE rimozione task $Name : $($_.Exception.Message)"
        }
    }
}

function Uninstall-HostSOC {
    Write-Host "=== HostSOC - rimozione ==="
    Write-SocLog "Avvio rimozione HostSOC"

    # 1) Ferma agente e processi di monitoraggio avviati da questa cartella
    $stopped = 0
    try {
        $baseLower = $BaseDir.ToLower()
        Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue | Where-Object {
            $_.CommandLine -and $_.CommandLine.ToLower().Contains($baseLower) -and $_.CommandLine -match "control\.py|monitor\.py"
        } | ForEach-Object {
            try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop; $stopped++ } catch {}
        }
    } catch {}
    Write-Host "[OK] Processi HostSOC fermati: $stopped"
    Write-SocLog "Processi fermati: $stopped"

    # 2) Task (prima la scadenza della prova, poi gli altri)
    $order = @("HostSOC_TrialExpiry") + ($SocTasks | Where-Object { $_ -ne "HostSOC_TrialExpiry" })
    foreach ($name in $order) { Remove-SocTaskByName $name }

    # 3) Firewall: rimuove le regole HostSOC e ripristina l'outbound se necessario
    try {
        $rules = @(Get-NetFirewallRule -DisplayName "HostSOC_DNS", "HostSOC_TG" -ErrorAction SilentlyContinue)
        $needRestore = $rules.Count -gt 0
        $profiles = @(Get-NetFirewallProfile -Profile Domain, Private, Public -ErrorAction SilentlyContinue)
        if ($profiles | Where-Object { $_.DefaultOutboundAction -eq "Block" }) { $needRestore = $true }
        if ($rules.Count -gt 0) { $rules | Remove-NetFirewallRule -ErrorAction SilentlyContinue }
        if ($needRestore) {
            Set-NetFirewallProfile -Profile Domain, Private, Public -DefaultOutboundAction Allow -ErrorAction Stop
            Write-Host "[OK] Firewall ripristinato (outbound Allow, regole HostSOC rimosse)"
            Write-SocLog "Firewall ripristinato"
        } else {
            Write-Host "[OK] Nessuna regola firewall HostSOC da rimuovere"
        }
    } catch {
        Write-Warning "Ripristino firewall non riuscito: $($_.Exception.Message)"
        Write-SocLog "ERRORE firewall: $($_.Exception.Message)"
    }

    # 4) Criteri di audit e log USB riportati allo stato predefinito
    foreach ($a in $AuditPolicies) {
        & auditpol /set /subcategory:"$($a.Guid)" /success:disable /failure:disable | Out-Null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "[OK] Audit disattivato $($a.Guid)"
        } else {
            Write-Warning "auditpol fallito per $($a.Guid) (disattivazione)"
        }
    }
    & wevtutil sl $UsbLog /e:false | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "[OK] Log USB operativo riportato a disabilitato"
    } else {
        Write-Warning "Impossibile disabilitare il log USB operativo"
    }

    Write-Host ""
    Write-Host "Rimozione completata. I dati nella cartella base_dir e config.json NON sono stati eliminati."
    Write-SocLog "Rimozione completata"
    exit 0
}

if ($Uninstall) { Uninstall-HostSOC }

$PyW = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
if (-not $PyW) {
    $PyW = Get-ChildItem "$env:LOCALAPPDATA\Programs\Python" -Filter "pythonw.exe" -Recurse -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty FullName
}
if (-not $PyW -or -not (Test-Path $PyW)) {
    Write-Error "Impossibile trovare pythonw.exe. Verifica che Python sia installato."
    exit 1
}
$Py = Join-Path (Split-Path -Parent $PyW) "python.exe"

# Verifica che l'interprete scelto abbia tutte le dipendenze.
& $Py -c "import cv2, numpy, psutil, requests, PIL, sounddevice, scipy" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Error "Dipendenze Python mancanti per $Py. Esegui: `"$Py`" -m pip install -r `"$BaseDir\requirements.txt`""
    exit 1
}

if (-not (Test-Path (Join-Path $BaseDir "config.json"))) {
    Write-Warning "config.json non trovato in $BaseDir. Esegui prima 'python setup_config.py', altrimenti l'agente non potra inviare notifiche."
}

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Register-SocTask {
    param([string]$Name, [string]$Xml)
    $tmp = Join-Path $env:TEMP ("hostsoc_" + [guid]::NewGuid().ToString("N") + ".xml")
    try {
        [IO.File]::WriteAllText($tmp, $Xml, $Utf8NoBom)
        $out = & schtasks /Create /TN $Name /XML $tmp /F 2>&1
        if ($LASTEXITCODE -ne 0) { throw "Creazione $Name fallita: $out" }
        Write-Host "[OK] Task $Name"
        Write-SocLog "Task registrato: $Name"
    } finally {
        Remove-Item $tmp -Force -ErrorAction SilentlyContinue
    }
}

function New-SocTaskXml {
    param([string]$Description, [string]$Triggers, [string]$Arguments, [string]$Limit = "PT5M", [string]$Command = "")
    if (-not $Command) { $Command = $PyW }
    $cmd = [System.Security.SecurityElement]::Escape($Command)
    $argsXml = [System.Security.SecurityElement]::Escape($Arguments)
    $workXml = [System.Security.SecurityElement]::Escape($BaseDir)
    $descXml = [System.Security.SecurityElement]::Escape("HostSOC - $Description")
    return @"
<?xml version="1.0"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>$descXml</Description></RegistrationInfo>
  <Triggers>
$Triggers
  </Triggers>
  <Principals><Principal id="Author"><GroupId>S-1-5-32-544</GroupId><RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>$Limit</ExecutionTimeLimit>
    <Priority>7</Priority>
    <RestartOnFailure><Interval>PT1M</Interval><Count>3</Count></RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>$cmd</Command>
      <Arguments>$argsXml</Arguments>
      <WorkingDirectory>$workXml</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@
}

function EventTriggerXml([string]$Log, [string]$XPath) {
    $sub = "&lt;QueryList&gt;&lt;Query Id='0' Path='$Log'&gt;&lt;Select Path='$Log'&gt;$XPath&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;"
    return "<EventTrigger><Enabled>true</Enabled><Subscription>$sub</Subscription></EventTrigger>"
}

Write-Host "=== HostSOC setup ==="
Write-Host "Progetto: $BaseDir"
Write-Host "Python:   $PyW"
Write-SocLog "Avvio setup (TrialDays=$TrialDays)"

# 1) Criteri di audit
foreach ($a in $AuditPolicies) {
    & auditpol /set /subcategory:"$($a.Guid)" /"$($a.Mode)":enable | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "auditpol fallito per $($a.Guid) ($($a.Mode))"
    } else {
        Write-Host "[OK] Audit $($a.Guid) ($($a.Mode))"
    }
}

# 2) Log operativo USB (disabilitato di default su Windows)
& wevtutil sl $UsbLog /e:true | Out-Null
if ($LASTEXITCODE -eq 0) {
    Write-Host "[OK] Log USB operativo abilitato"
} else {
    Write-Warning "Impossibile abilitare il log USB operativo"
}

# 3) Task Scheduler
# Se esiste una scadenza di prova precedente, viene rimossa (conversione a permanente o nuova prova).
$oldExpiry = Get-ScheduledTask -TaskName "HostSOC_TrialExpiry" -ErrorAction SilentlyContinue
if ($oldExpiry) {
    try {
        Unregister-ScheduledTask -TaskName "HostSOC_TrialExpiry" -Confirm:$false -ErrorAction Stop
        Write-Host "[OK] Rimossa precedente scadenza di prova"
    } catch {
        Write-Warning "Impossibile rimuovere la precedente scadenza di prova: $($_.Exception.Message)"
    }
}

$MonitorScript = '"' + (Join-Path $BaseDir "monitor.py") + '"'
$ControlScript = '"' + (Join-Path $BaseDir "control.py") + '"'

# 3.1 Agente continuo all'accesso (ritardo breve per non farlo sembrare assente)
$tControl = @"
    <LogonTrigger><Enabled>true</Enabled><Delay>PT3S</Delay></LogonTrigger>
"@
Register-SocTask "HostSOC_Control" (New-SocTaskXml "Agente comandi Telegram" $tControl $ControlScript "PT0S")

# 3.2 Tentativi di accesso falliti (EventID 4625 locale, LogonType 2/7)
$tIntrusion = EventTriggerXml "Security" "*[System[(EventID=4625)] and EventData[Data[@Name='LogonType']='2' or Data[@Name='LogonType']='7']]"
Register-SocTask "HostSOC_Intrusion" (New-SocTaskXml "Allerta accesso fallito" $tIntrusion "$MonitorScript intrusion")

# 3.3 Sblocco e blocco sessione
$tUnlock = "<SessionStateChangeTrigger><Enabled>true</Enabled><StateChange>SessionUnlock</StateChange></SessionStateChangeTrigger>"
Register-SocTask "HostSOC_Unlock" (New-SocTaskXml "Verifica volto allo sblocco" $tUnlock "$MonitorScript login")

$tLock = "<SessionStateChangeTrigger><Enabled>true</Enabled><StateChange>SessionLock</StateChange></SessionStateChangeTrigger>"
Register-SocTask "HostSOC_Lock" (New-SocTaskXml "Riepilogo sessione al blocco" $tLock "$MonitorScript lock")

# 3.4 Avvio / risveglio (logon con ritardo + ripresa dallo sleep, Kernel-Power 107)
$tBoot = @"
    <LogonTrigger><Enabled>true</Enabled><Delay>PT8S</Delay></LogonTrigger>
    $(EventTriggerXml "System" "*[System[Provider[@Name='Microsoft-Windows-Kernel-Power'] and EventID=107]]")
"@
Register-SocTask "HostSOC_Boot" (New-SocTaskXml "Notifica avvio o risveglio" $tBoot "$MonitorScript boot")

# 3.5 Variazione alimentazione (Kernel-Power 105)
$tPower = EventTriggerXml "System" "*[System[Provider[@Name='Microsoft-Windows-Kernel-Power'] and EventID=105]]"
Register-SocTask "HostSOC_Power" (New-SocTaskXml "Notifica variazione alimentazione" $tPower "$MonitorScript power")

# 3.6 Dispositivo USB collegato (DriverFrameworks-UserMode/Operational, EventID 2003)
$tUsb = EventTriggerXml "Microsoft-Windows-DriverFrameworks-UserMode/Operational" "*[System[(EventID=2003)]]"
Register-SocTask "HostSOC_USB" (New-SocTaskXml "Notifica dispositivo USB collegato" $tUsb "$MonitorScript usb")

Write-Host ""
Write-Host "Configurazione completata: 7 attivita pianificate (Control, Intrusion, Unlock, Lock, Boot, Power, USB)."

if ($TrialDays -gt 0) {
    $expiry = (Get-Date).AddDays($TrialDays)
    $boundary = $expiry.ToString("yyyy-MM-ddTHH:mm:ss")
    $tExpiry = "<TimeTrigger><StartBoundary>$boundary</StartBoundary><Enabled>true</Enabled></TimeTrigger>"
    $psExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    $uninstallArgs = "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $BaseDir 'setup_tasks.ps1')`" -Uninstall"
    Register-SocTask "HostSOC_TrialExpiry" (New-SocTaskXml -Description "Scadenza prova: rimozione automatica HostSOC" -Triggers $tExpiry -Arguments $uninstallArgs -Limit "PT10M" -Command $psExe)
    Write-Host ""
    Write-Host ("Modalita PROVA: scade il {0} (tra {1} giorni)." -f $expiry.ToString("dd/MM/yyyy HH:mm"), $TrialDays)
    Write-Host "Alla scadenza HostSOC viene rimosso automaticamente (task, agente, firewall, audit); i dati in C:\HostSOC restano."
    Write-Host "Se il PC e spento alla scadenza, la pulizia parte al primo avvio successivo."
    Write-Host "Per rendere l'installazione permanente: .\setup_tasks.ps1"
} else {
    Write-Host "Installazione permanente: nessuna scadenza automatica."
    Write-Host "Per rimuovere tutto: .\setup_tasks.ps1 -Uninstall"
}

if (-not (Test-Path (Join-Path $BaseDir "config.json"))) {
    Write-Host "Prossimi passi: python setup_config.py  ->  python doctor.py --send-test"
} else {
    Write-Host "Prossimo passo: python doctor.py --send-test"
}
