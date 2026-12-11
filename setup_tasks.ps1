# Script di configurazione criteri di audit Windows e Task Scheduler (eseguire come Amministratore)
$BaseDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PyW = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
if (-not $PyW) {
    $PyW = Get-ChildItem "$env:LOCALAPPDATA\Programs\Python" -Filter "pythonw.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $PyW) {
    Write-Error "Impossibile trovare pythonw.exe. Verifica che Python sia installato."
    exit 1
}

$Utf8NoBom = [System.Text.UTF8Encoding]::new($false)

# Abilita auditing Windows tramite GUID universali (indipendenti dalla lingua del sistema)
auditpol /set /subcategory:"{0CCE9215-69AE-11D9-BED3-505054503030}" /failure:enable | Out-Null
auditpol /set /subcategory:"{0CCE923F-69AE-11D9-BED3-505054503030}" /failure:enable | Out-Null
auditpol /set /subcategory:"{0CCE9248-69AE-11D9-BED3-505054503030}" /success:enable | Out-Null

# Task 1: Agente continuo all'accesso utente
schtasks /Create /TN "HostSOC_Control" /TR "`"$PyW`" `"$BaseDir\control.py`"" /SC ONLOGON /RL HIGHEST /F | Out-Null

# Task 2: Allerta tentativi di accesso falliti (EventID 4625 locale)
$IntXml = @"
<?xml version="1.0"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Subscription>&lt;QueryList&gt;&lt;Query Id='0' Path='Security'&gt;&lt;Select Path='Security'&gt;*[System[(EventID=4625)] and EventData[Data[@Name='LogonType']='2' or Data[@Name='LogonType']='7']]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;</Subscription>
    </EventTrigger>
  </Triggers>
  <Principals><Principal id="Author"><GroupId>S-1-5-32-544</GroupId><RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><Enabled>true</Enabled></Settings>
  <Actions Context="Author"><Exec><Command>$PyW</Command><Arguments>"$BaseDir\monitor.py" intrusion</Arguments></Exec></Actions>
</Task>
"@
[IO.File]::WriteAllText("$BaseDir\tmp_int.xml", $IntXml, $Utf8NoBom)
schtasks /Create /TN "HostSOC_Intrusion" /XML "$BaseDir\tmp_int.xml" /F | Out-Null
Remove-Item "$BaseDir\tmp_int.xml" -Force

# Task 3 & 4: Sblocco e Blocco sessione
$UnlockXml = @"
<?xml version="1.0"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <SessionStateChangeTrigger><Enabled>true</Enabled><StateChange>SessionUnlock</StateChange></SessionStateChangeTrigger>
  </Triggers>
  <Principals><Principal id="Author"><GroupId>S-1-5-32-544</GroupId><RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><Enabled>true</Enabled></Settings>
  <Actions Context="Author"><Exec><Command>$PyW</Command><Arguments>"$BaseDir\monitor.py" login</Arguments></Exec></Actions>
</Task>
"@
[IO.File]::WriteAllText("$BaseDir\tmp_unlock.xml", $UnlockXml, $Utf8NoBom)
schtasks /Create /TN "HostSOC_Unlock" /XML "$BaseDir\tmp_unlock.xml" /F | Out-Null
Remove-Item "$BaseDir\tmp_unlock.xml" -Force

$LockXml = $UnlockXml -replace "SessionUnlock", "SessionLock" -replace '" login', '" lock'
[IO.File]::WriteAllText("$BaseDir\tmp_lock.xml", $LockXml, $Utf8NoBom)
schtasks /Create /TN "HostSOC_Lock" /XML "$BaseDir\tmp_lock.xml" /F | Out-Null
Remove-Item "$BaseDir\tmp_lock.xml" -Force

Write-Host "Configurazione Task Scheduler completata."
