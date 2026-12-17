# Script di configurazione criteri di audit Windows, log USB e Task Scheduler.
# Eseguire da PowerShell come Amministratore.

$ErrorActionPreference = "Stop"
$BaseDir = Split-Path -Parent $MyInvocation.MyCommand.Path

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "Eseguire questo script da PowerShell come Amministratore."
    exit 1
}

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
    } finally {
        Remove-Item $tmp -Force -ErrorAction SilentlyContinue
    }
}

function New-SocTaskXml {
    param([string]$Description, [string]$Triggers, [string]$Arguments, [string]$Limit = "PT5M")
    $cmd = [System.Security.SecurityElement]::Escape($PyW)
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

# 1) Criteri di audit
$audit = @(
    @{ Guid = "{0CCE9215-69AE-11D9-BED3-505054503030}"; Mode = "failure" },
    @{ Guid = "{0CCE923F-69AE-11D9-BED3-505054503030}"; Mode = "failure" },
    @{ Guid = "{0CCE9248-69AE-11D9-BED3-505054503030}"; Mode = "success" }
)
foreach ($a in $audit) {
    & auditpol /set /subcategory:"$($a.Guid)" /"$($a.Mode)":enable | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "auditpol fallito per $($a.Guid) ($($a.Mode))"
    } else {
        Write-Host "[OK] Audit $($a.Guid) ($($a.Mode))"
    }
}

# 2) Log operativo USB (disabilitato di default su Windows)
& wevtutil sl "Microsoft-Windows-DriverFrameworks-UserMode/Operational" /e:true | Out-Null
if ($LASTEXITCODE -eq 0) {
    Write-Host "[OK] Log USB operativo abilitato"
} else {
    Write-Warning "Impossibile abilitare il log USB operativo"
}

# 3) Task Scheduler
$MonitorScript = '"' + (Join-Path $BaseDir "monitor.py") + '"'
$ControlScript = '"' + (Join-Path $BaseDir "control.py") + '"'

# 3.1 Agente continuo all'accesso
$tControl = @"
    <LogonTrigger><Enabled>true</Enabled><Delay>PT10S</Delay></LogonTrigger>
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
    <LogonTrigger><Enabled>true</Enabled><Delay>PT20S</Delay></LogonTrigger>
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
if (-not (Test-Path (Join-Path $BaseDir "config.json"))) {
    Write-Host "Prossimi passi: python setup_config.py  ->  python doctor.py --send-test"
} else {
    Write-Host "Prossimo passo: python doctor.py --send-test"
}
