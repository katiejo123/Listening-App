# One-time setup for Windows 10/11. Run from this folder in PowerShell:
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1
# Add -KeepAwake to stop the laptop sleeping while plugged in (needed for 24/7 listening).
param([switch]$KeepAwake)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Python 3.11 or newer is required. Install it from python.org and tick 'Add python.exe to PATH'."
}
python -c "import sys; assert sys.version_info >= (3,11), 'Need Python 3.11+'"

python -m venv .venv
$py  = Join-Path $root ".venv\Scripts\python.exe"
$pyw = Join-Path $root ".venv\Scripts\pythonw.exe"
& $py -m pip install --upgrade pip
& $py -m pip install -r requirements.txt

& $py -m kitchen init
& $py -m kitchen setkey
Write-Host "Downloading speech and embedding models (one time, a few hundred MB)..."
& $py -m kitchen warmup

function Register-Kitchen($name, $arguments, $triggers, $restart) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
    $action = New-ScheduledTaskAction -Execute $pyw -Argument "-m kitchen $arguments" -WorkingDirectory $root
    $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
    if ($restart) {
        $settings.RestartCount = 999
        $settings.RestartInterval = (New-TimeSpan -Minutes 1)
    }
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $triggers -Principal $principal -Settings $settings | Out-Null
}

# listener: starts at login, restarts itself if it ever stops
Register-Kitchen "Kitchen Capture" "capture" (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME) $true

# analysis three times a day (the 3-per-day notification cap is enforced in code)
$times = @("09:00","13:00","18:00") | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ }
Register-Kitchen "Kitchen Analyze" "analyze" $times $false

# reminders you accepted + button taps from your phone, every 15 minutes
$rem = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 15) -RepetitionDuration (New-TimeSpan -Days 9999)
Register-Kitchen "Kitchen Remind" "remind" $rem $false

# weekly retraining of the local filter (it only switches on if it is good enough)
Register-Kitchen "Kitchen Train" "train" (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At "03:00") $false

# fridge photo as a safety net if no door sensor is wired up (does nothing until a camera is added and turned on)
$fr = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Hours 6) -RepetitionDuration (New-TimeSpan -Days 9999)
Register-Kitchen "Kitchen Fridge" "fridge scan" $fr $false

# dashboard: always available on this laptop, plus a desktop shortcut that opens it
Register-Kitchen "Kitchen Dashboard" "ui" (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME) $true
$lnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "Kitchen.lnk"
$sc = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$sc.TargetPath = $pyw
$sc.Arguments = "-m kitchen ui --open"
$sc.WorkingDirectory = $root
$sc.Description = "Open the Kitchen dashboard"
$sc.Save()
Write-Host "Desktop shortcut created: Kitchen"

if ($KeepAwake) {
    powercfg /change standby-timeout-ac 0
    powercfg /change hibernate-timeout-ac 0
    powercfg /change monitor-timeout-ac 10
    Write-Host "Sleep disabled while plugged in (screen still turns off after 10 minutes)."
}

Start-ScheduledTask -TaskName "Kitchen Capture"
Start-ScheduledTask -TaskName "Kitchen Dashboard"
Write-Host ""
Write-Host "Done. Listening has started. Check it with:  .\.venv\Scripts\python.exe -m kitchen status"
Write-Host "Also: Windows Settings > Privacy > Microphone > allow desktop apps."
