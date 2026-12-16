# One-time setup for Windows 10/11. The installer (KitchenSetup.exe) and Kitchen.bat run this for you.
# By hand, from this folder in PowerShell:
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1 -KeepAwake
#
# It does not use any Python you may have installed. It fetches its own private Python 3.12 (with the small "uv"
# tool, kept inside this folder), so a too-new or missing Python can't break it.
#
#   -KeepAwake    stop the laptop sleeping while plugged in (needed for all-day listening)
#   -Unattended   never stop to ask anything (no API key prompt); add the key later on the Health page
#   -NoTasks      don't create the scheduled tasks (used by the automated build test)
param([switch]$KeepAwake, [switch]$Unattended, [switch]$NoTasks)
# "Continue" so that programs writing progress to stderr (uv, pip) don't count as failures in Windows PowerShell;
# every step that matters is checked explicitly instead.
$ErrorActionPreference = "Continue"
$ProgressPreference = "SilentlyContinue"  # makes downloads much faster in Windows PowerShell
if ($env:KITCHEN_UNATTENDED -eq "1") { $Unattended = $true }
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

# Keep a copy of everything this window shows, for troubleshooting: %LOCALAPPDATA%\KitchenAssistant\setup.log
$logDir = Join-Path $env:LOCALAPPDATA "KitchenAssistant"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
try { Start-Transcript -Path (Join-Path $logDir "setup.log") -Force | Out-Null } catch { }

function Step($text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }
function Check($what) {
    if ($LASTEXITCODE -ne 0) { throw "$what failed (see the messages above). Run setup again once that's fixed; it picks up where it stopped." }
}

# An update while Kitchen is running: stop it first, or Windows won't let its files be replaced.
$running = Get-Process python, pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$root\*" }
if ($running) {
    Step "Stopping Kitchen while it updates"
    Get-ScheduledTask -TaskName "Kitchen *" -ErrorAction SilentlyContinue | Stop-ScheduledTask -ErrorAction SilentlyContinue
    $running | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
}

# ---------------------------------------------------------------------------------------------- uv + Python
$UvVersion = "0.13.14"
$UvSha256  = "6590eab7ee7abf178b34ac8213e3b9ecff61c79c04a4f84cc381481cd0269113"
$tools = Join-Path $root ".tools"
$uv = Join-Path $tools "uv.exe"
New-Item -ItemType Directory -Force -Path $tools | Out-Null
$env:UV_PYTHON_INSTALL_DIR = Join-Path $tools "python"
$env:UV_CACHE_DIR = Join-Path $tools "cache"
$env:UV_PYTHON_PREFERENCE = "only-managed"   # never pick up a system Python (3.14, 3.15 ...)
$env:UV_NO_PROGRESS = "1"

if (-not (Test-Path $uv)) {
    Step "Getting the installer helper (uv $UvVersion)"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $zip = Join-Path $tools "uv.zip"
    Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip" -OutFile $zip -ErrorAction Stop
    $got = (Get-FileHash -Algorithm SHA256 $zip).Hash.ToLower()
    if ($got -ne $UvSha256) { Remove-Item $zip; throw "The downloaded helper didn't match its expected fingerprint, so it wasn't used. Check the internet connection and run setup again." }
    Expand-Archive -Force -Path $zip -DestinationPath $tools -ErrorAction Stop
    Remove-Item $zip
}

Step "Getting Kitchen's own Python 3.12"
& $uv python install 3.12
Check "Downloading Python"

$py  = Join-Path $root ".venv\Scripts\python.exe"
$pyw = Join-Path $root ".venv\Scripts\pythonw.exe"
if (Test-Path $py) {
    & $py -c "import sys; assert sys.version_info[:2] == (3,12)" 2>$null
    if ($LASTEXITCODE -ne 0) { Write-Host "Replacing an environment made with a different Python..."; Remove-Item -Recurse -Force (Join-Path $root ".venv") }
}
if (-not (Test-Path $py)) {
    & $uv venv --python 3.12 (Join-Path $root ".venv")
    Check "Creating the private Python environment"
}

Step "Installing Kitchen's parts (a few minutes the first time)"
$lock = Join-Path $root "requirements-windows.lock"
if (Test-Path $lock) { & $uv pip install --python $py -r $lock } else { & $uv pip install --python $py -r (Join-Path $root "requirements.txt") }
Check "Installing the required packages"

Step "Preparing Kitchen"
& $py -m kitchen init
Check "Initializing Kitchen"
if (-not $Unattended) { & $py -m kitchen setkey --optional }

Step "Downloading the speech and voice models (one time, a few hundred MB)"
& $py -m kitchen warmup
Check "Downloading the speech models"
Set-Content -Path (Join-Path $root ".venv\kitchen-ready") -Value "ok"

# ---------------------------------------------------------------------------------------------- background tasks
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
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $triggers -Principal $principal -Settings $settings -ErrorAction Stop | Out-Null
}

if (-not $NoTasks) {
  Step "Setting up the background tasks"
  try {
    $forever = New-TimeSpan -Days 9999
    # listener: starts at sign-in; the watchdog below restarts it if it ever stops
    Register-Kitchen "Kitchen Capture" "capture" (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME) $true
    # analysis three times a day (the 3-per-day notification cap is enforced in code)
    $times = @("09:00","13:00","18:00") | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ }
    Register-Kitchen "Kitchen Analyze" "analyze" $times $false
    # reminders you accepted + button taps from your phone, every 15 minutes
    $rem = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 15) -RepetitionDuration $forever
    Register-Kitchen "Kitchen Remind" "remind" $rem $false
    # weekly retraining of the local filter (it only switches on if it is good enough)
    Register-Kitchen "Kitchen Train" "train" (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At "03:00") $false
    # fridge photo as a safety net if no door sensor is wired up (does nothing until a camera is added and turned on)
    $fr = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Hours 6) -RepetitionDuration $forever
    Register-Kitchen "Kitchen Fridge" "fridge scan" $fr $false
    # watchdog: every 5 minutes, restarts anything that stopped and tells your phone if listening stays off
    $wd = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration $forever
    Register-Kitchen "Kitchen Watchdog" "watchdog" $wd $false
    # dashboard: always available on this laptop
    Register-Kitchen "Kitchen Dashboard" "ui" (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME) $true

    # desktop icon (the installer makes its own; this is for people who unzipped the folder)
    if (-not (Test-Path (Join-Path $root "unins000.exe"))) {
        $lnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "Kitchen.lnk"
        $sc = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
        $sc.TargetPath = $pyw
        $sc.Arguments = "-m kitchen ui --open"
        $sc.WorkingDirectory = $root
        $ico = Join-Path $root "installer\kitchen.ico"
        if (Test-Path $ico) { $sc.IconLocation = $ico }
        $sc.Description = "Open the Kitchen dashboard"
        $sc.Save()
        Write-Host "Desktop icon created: Kitchen"
    }

    if ($KeepAwake) {
        powercfg /change standby-timeout-ac 0
        powercfg /change hibernate-timeout-ac 0
        powercfg /change monitor-timeout-ac 10
        Write-Host "Sleep turned off while plugged in (the screen still turns off after 10 minutes)."
    }

    Start-ScheduledTask -TaskName "Kitchen Capture"
    Start-ScheduledTask -TaskName "Kitchen Dashboard"
  } catch {
    Write-Host ""
    Write-Host "Couldn't set up the background tasks: $($_.Exception.Message)" -ForegroundColor Yellow
    Write-Host "Kitchen is installed, but it won't start by itself. The Health page shows this too; send setup.log for a fix."
  }
}

Step "Checking everything works"
Start-Sleep -Seconds 5
& $py -m kitchen doctor --quick
Write-Host ""
Write-Host "Setup finished. Open Kitchen from the desktop icon; its Health page shows anything left to do." -ForegroundColor Green
Write-Host "If you haven't yet: Windows Settings > Privacy > Microphone > let desktop apps use the microphone."
exit 0
