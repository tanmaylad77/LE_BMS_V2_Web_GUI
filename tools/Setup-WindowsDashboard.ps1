# Run in the Windows user session that will own the dashboard and Edge app.
[CmdletBinding()]
param(
    [string]$RepoPath,
    [string]$RuntimePath = (Join-Path $env:LOCALAPPDATA 'LE-BMS\runtimes\dashboard'),
    [string]$StatePath = (Join-Path $env:LOCALAPPDATA 'LE-BMS\web-state'),
    [string]$PythonExe,
    [string]$TaskName = 'LE BMS Dashboard',
    [ValidateRange(1,65535)][int]$Port = 8000,
    [switch]$AdoptExistingTask,
    [switch]$BackendOnly,
    [string]$ReplaceUrl
)
$ErrorActionPreference = 'Stop'

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE." }
}

if ([string]::IsNullOrWhiteSpace($RepoPath)) { $RepoPath = Split-Path -Parent $PSScriptRoot }
$RepoPath = (Resolve-Path -LiteralPath $RepoPath).ProviderPath
$RuntimePath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($RuntimePath)
$StatePath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($StatePath)
$entry = Join-Path $RepoPath 'tools\windows_dashboard.py'
if (!(Test-Path -LiteralPath $entry -PathType Leaf)) { throw 'Choose a GUI checkout containing the Windows launcher.' }
if ($TaskName -match '[\\/"*?\[\]]' -or [string]::IsNullOrWhiteSpace($TaskName)) { throw 'Choose a task name without path separators or wildcards.' }
if ($BackendOnly -and $ReplaceUrl) { throw 'ReplaceUrl requires desktop app installation.' }
$python = Join-Path $RuntimePath 'Scripts\python.exe'
$pythonw = Join-Path $RuntimePath 'Scripts\pythonw.exe'
$taskArgs = '"{0}" serve --port {1} --state-dir "{2}"' -f $entry,$Port,$StatePath
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
# Enumerate the root folder. A task lookup failure must never masquerade as a missing task.
$task = Get-ScheduledTask -TaskPath '\' | Where-Object TaskName -eq $TaskName
$update = $false
if ($task) {
    $actions = @($task.Actions)
    $principal = $task.Principal.UserId
    if ($principal -notmatch '^S-1-') {
        $principal = ([Security.Principal.NTAccount]$principal).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    if ($principal -ne $identity.User.Value -or $task.Principal.LogonType -ne 'Interactive' -or
        $task.Principal.RunLevel -eq 'Highest' -or $actions.Count -ne 1 -or
        $actions[0].Execute -ne $pythonw -or $actions[0].WorkingDirectory -ne $RepoPath -or
        $task.Settings.MultipleInstances -ne 'IgnoreNew' -or $task.State -eq 'Disabled') {
        throw 'A different task already uses this name. Inspect its user, action and settings.'
    }
    if ($actions[0].Arguments -ne $taskArgs) {
        $oldEntry = Join-Path $env:LOCALAPPDATA 'LE-BMS\launch_dashboard.py'
        if (!$AdoptExistingTask -or $actions[0].Arguments.Trim('"') -ne $oldEntry -or
            $Port -ne 8000 -or $StatePath -ne (Join-Path $env:LOCALAPPDATA 'LE-BMS\web-state') -or
            !(Test-Path -LiteralPath (Join-Path $StatePath 'access.sqlite3') -PathType Leaf)) {
            throw 'The existing task uses different arguments. Check the state, paths and legacy migration instructions.'
        }
        $update = $true
    }
}

if (!(Test-Path -LiteralPath (Join-Path $RuntimePath 'pyvenv.cfg') -PathType Leaf)) {
    if (Test-Path -LiteralPath $RuntimePath) { throw 'Use a new runtime directory or an existing dashboard virtual environment.' }
    if ($PythonExe) { Invoke-Checked $PythonExe @('-m','venv',$RuntimePath) }
    else { Invoke-Checked 'py' @('-3.13','-m','venv',$RuntimePath) }
}
Push-Location -LiteralPath $RepoPath
try {
    # A working runtime can be in use by a live server. Never upgrade it in place.
    @'
import sys
try:
    import server.main, win32com.client, uvicorn
except ImportError:
    sys.exit(1)
'@ | & $python -
    if ($LASTEXITCODE -ne 0) {
        if ($task -and $task.State -eq 'Running') { throw 'Active runtime failed import checks. Repair it during maintenance.' }
        Invoke-Checked $python @('-m','pip','install','-r','requirements.txt','-c','tools/windows-constraints.txt')
        Invoke-Checked $python @('-c','import server.main, win32com.client, uvicorn')
    }
    $previous = @{}
    foreach ($key in @('LE_BMS_DATA_DIR','LE_BMS_MODE','LE_BMS_PUBLIC_URL')) {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
    }
    try {
        $env:LE_BMS_DATA_DIR = $StatePath
        $env:LE_BMS_MODE = 'local'
        $env:LE_BMS_PUBLIC_URL = "http://127.0.0.1:$Port"
        # list initializes and checks the private state using the existing ACL policy.
        $accounts = @(Invoke-Checked $python @('-m','server.manage','list'))
        if (!$accounts.Count) {
            $account = Read-Host 'Choose the first dashboard admin username'
            if ([string]::IsNullOrWhiteSpace($account)) { throw 'A username is required to finish setup.' }
            Invoke-Checked $python @('-m','server.manage','create-admin',$account)
        }
    } finally {
        foreach ($key in $previous.Keys) { [Environment]::SetEnvironmentVariable($key,$previous[$key],'Process') }
    }
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument $taskArgs -WorkingDirectory $RepoPath
    $logon = New-ScheduledTaskTrigger -AtLogOn -User $identity.Name
    try {
        if (!$task) {
            $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
            $owner = New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType Interactive -RunLevel Limited
            $null = Register-ScheduledTask -TaskPath '\' -TaskName $TaskName -Action $action -Trigger $logon -Principal $owner -Settings $settings
        } else {
            $triggers = @($task.Triggers | Where-Object { $_ })
            $hasLogon = $triggers | Where-Object {
                $_.CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger' -and $_.Enabled -ne $false -and
                ($_.UserId -eq $identity.Name -or $_.UserId -eq $identity.User.Value)
            }
            if (!$hasLogon) { $triggers += $logon }
            if (!$hasLogon -or $update) {
                $null = Set-ScheduledTask -TaskPath '\' -TaskName $TaskName -Action $action -Trigger $triggers
            }
        }
    } catch {
        if ($_.CategoryInfo.Category -eq 'PermissionDenied' -or $_.Exception.HResult -eq -2147024891) {
            throw 'Task Scheduler denied the change. For a protected existing task, rerun setup with -AdoptExistingTask -BackendOnly from an elevated PowerShell under the same Windows account. Then rerun desktop setup in the ordinary session.'
        }
        throw
    }
    if ($BackendOnly) {
        Invoke-Checked $python @($entry,'ensure','--port',"$Port",'--task',$TaskName)
    } else {
        $installArgs = @($entry,'install-app','--port',"$Port",'--task',$TaskName)
        if ($ReplaceUrl) { $installArgs += @('--replace-url',$ReplaceUrl) }
        Invoke-Checked $python $installArgs
    }
} finally { Pop-Location }
