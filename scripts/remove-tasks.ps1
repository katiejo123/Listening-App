# Used by the uninstaller: stop Kitchen and remove its scheduled tasks. Your data folder is left alone.
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Get-ScheduledTask -TaskName "Kitchen *" -ErrorAction SilentlyContinue | ForEach-Object {
    Stop-ScheduledTask -TaskName $_.TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $_.TaskName -Confirm:$false -ErrorAction SilentlyContinue
}
Get-Process python, pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$root\*" } | Stop-Process -Force -ErrorAction SilentlyContinue
