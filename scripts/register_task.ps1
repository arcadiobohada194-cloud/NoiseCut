<#
.SYNOPSIS
    一键注册、查看或卸载 Windows 任务计划程序（开机登录 + 休眠唤醒 + 每 3 小时静默增量追平同步）。

.DESCRIPTION
    使用 pythonw.exe 无黑框静默执行 scripts\sync_once.py，并将运行日志写入 logs\auto_sync.log。
    支持三种触发条件：
      1. 用户开机登录（默认延迟 30 秒，等待校园网/Wi-Fi 自动连上）
      2. 电脑从睡眠/休眠唤醒（System 日志 Power-Troubleshooter Event ID 1，延迟 20 秒）
      3. 开机期间每 3 小时定期增量巡检

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1
    powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -Status
    powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -Unregister
#>

[CmdletBinding()]
param(
    [switch]$Unregister,
    [switch]$Status,
    [string]$TaskName = "NoiseCut_AutoSync",
    [int]$IntervalHours = 3,
    [int]$StartupDelaySeconds = 30,
    [string]$PythonExe = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$SyncScript  = Join-Path $ProjectRoot "scripts\sync_once.py"
$LogDir      = Join-Path $ProjectRoot "logs"
$LogFile     = Join-Path $LogDir "auto_sync.log"

function Resolve-PythonwPath {
    param([string]$HintPath)

    if ($HintPath -and (Test-Path $HintPath)) {
        $dir = Split-Path -Parent $HintPath
        $pw = Join-Path $dir "pythonw.exe"
        if (Test-Path $pw) { return $pw }
        return $HintPath
    }

    # 1. 检查 LocalAppData 下的官方 Python 安装（避开 WindowsApps 占位 stub）
    $localPyRoot = Join-Path $env:LOCALAPPDATA "Python"
    if (Test-Path $localPyRoot) {
        $found = Get-ChildItem -Path $localPyRoot -Filter "pythonw.exe" -Recurse -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -notmatch "WindowsApps" } |
            Sort-Object FullName -Descending |
            Select-Object -First 1
        if ($found) { return $found.FullName }
    }

    # 2. 通过 py 启动器定位真实解释器
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $realPy = (& $pyLauncher.Source -c "import sys; print(sys.executable)" 2>$null).Trim()
            if ($realPy -and (Test-Path $realPy) -and ($realPy -notmatch "WindowsApps")) {
                $pw = Join-Path (Split-Path -Parent $realPy) "pythonw.exe"
                if (Test-Path $pw) { return $pw }
                return $realPy
            }
        } catch {}
    }

    # 3. 检查 PATH 中非 WindowsApps 的 pythonw / python
    foreach ($cmdName in @("pythonw", "python")) {
        $cmds = Get-Command $cmdName -All -ErrorAction SilentlyContinue |
            Where-Object { $_.Source -and ($_.Source -notmatch "WindowsApps") }
        foreach ($c in $cmds) {
            if (Test-Path $c.Source) {
                $pw = Join-Path (Split-Path -Parent $c.Source) "pythonw.exe"
                if (Test-Path $pw) { return $pw }
                return $c.Source
            }
        }
    }

    throw "未能自动找到可用的 pythonw.exe，请通过 -PythonExe 参数手动指定 Python 路径。"
}

function Show-TaskStatus {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $task) {
        Write-Host "[未注册] 任务计划 '$TaskName' 当前不存在。" -ForegroundColor Yellow
        return
    }
    $info = Get-ScheduledTaskInfo -TaskName $TaskName
    Write-Host "==========================================" -ForegroundColor Cyan
    Write-Host "任务名称 : $($task.TaskName)"
    Write-Host "当前状态 : $($task.State)"
    Write-Host "上次运行 : $($info.LastRunTime)"
    Write-Host "上次结果 : $($info.LastTaskResult) (0 表示成功)"
    Write-Host "下次运行 : $($info.NextRunTime)"
    Write-Host "执行动作 : $($task.Actions[0].Execute) $($task.Actions[0].Arguments)"
    Write-Host "日志文件 : $LogFile"
    Write-Host "==========================================" -ForegroundColor Cyan

    if (Test-Path $LogFile) {
        Write-Host "`n--- 最近 15 行同步日志 ---" -ForegroundColor DarkCyan
        Get-Content -Path $LogFile -Tail 15 -Encoding UTF8
    }
}

if ($Status) {
    Show-TaskStatus
    exit 0
}

if ($Unregister) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "[已卸载] 已成功移除 Windows 任务计划 '$TaskName'。" -ForegroundColor Green
    } else {
        Write-Host "[跳过] 任务计划 '$TaskName' 不存在，无需卸载。" -ForegroundColor Yellow
    }
    exit 0
}

if (-not (Test-Path $SyncScript)) {
    throw "未找到同步脚本：$SyncScript"
}
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}

$PythonwPath = Resolve-PythonwPath -HintPath $PythonExe
$Arguments = "`"$SyncScript`" --log-file `"$LogFile`""

$Action = New-ScheduledTaskAction `
    -Execute $PythonwPath `
    -Argument $Arguments `
    -WorkingDirectory $ProjectRoot

# 触发器 1：用户开机登录（延迟等待连网）+ 期间每 N 小时周期巡检
$LogonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$LogonTrigger.Delay = "PT${StartupDelaySeconds}S"
$LogonTrigger.Repetition = (New-ScheduledTaskTrigger -Once -At (Get-Date) `
    -RepetitionInterval (New-TimeSpan -Hours $IntervalHours)).Repetition

# 触发器 2：系统从睡眠/休眠唤醒（Microsoft-Windows-Power-Troubleshooter Event ID 1）
$Triggers = @($LogonTrigger)
try {
    $EventTriggerClass = Get-CimClass -ClassName "MSFT_TaskEventTrigger" -Namespace "Root/Microsoft/Windows/TaskScheduler"
    $WakeTrigger = New-CimInstance -CimClass $EventTriggerClass -ClientOnly
    $WakeTrigger.Enabled = $true
    $WakeTrigger.Delay = "PT20S"
    $WakeTrigger.Subscription = "<QueryList><Query Id='0' Path='System'><Select Path='System'>*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]</Select></Query></QueryList>"
    $Triggers += $WakeTrigger
} catch {
    Write-Warning "创建睡眠唤醒事件触发器时跳过（将保留开机登录与周期巡检触发器）：$_"
}

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 20) `
    -MultipleInstances IgnoreNew

$Principal = New-ScheduledTaskPrincipal `
    -UserId $env:USERNAME `
    -LogonType Interactive `
    -RunLevel Limited

$WakeRegistered = $false
try {
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Description "NoiseCut（降噪台）：开机登录/休眠唤醒静默增量追平同步" `
        -Action $Action `
        -Trigger $Triggers `
        -Settings $Settings `
        -Principal $Principal `
        -Force | Out-Null
    $WakeRegistered = ($Triggers.Count -gt 1)
} catch {
    if ($Triggers.Count -gt 1) {
        Write-Warning "当前用户权限注册 System 唤醒事件触发器受限，自动平滑降级为「开机登录延迟 ${StartupDelaySeconds}s + 每 ${IntervalHours} 小时定巡」：$($_.Exception.Message)"
        Register-ScheduledTask `
            -TaskName $TaskName `
            -Description "NoiseCut（降噪台）：开机登录与定期静默增量追平同步" `
            -Action $Action `
            -Trigger @($LogonTrigger) `
            -Settings $Settings `
            -Principal $Principal `
            -Force | Out-Null
        $WakeRegistered = $false
    } else {
        throw
    }
}

$TriggerSummary = if ($WakeRegistered) {
    "开机登录延迟 ${StartupDelaySeconds}s + 休眠唤醒延迟 20s + 每 ${IntervalHours} 小时定巡"
} else {
    "开机登录延迟 ${StartupDelaySeconds}s + 每 ${IntervalHours} 小时定巡"
}

Write-Host "[注册成功] 已创建 Windows 静默自动同步任务 '$TaskName'！" -ForegroundColor Green
Write-Host "  - 解释器   : $PythonwPath"
Write-Host "  - 触发策略 : $TriggerSummary"
Write-Host "  - 日志位置 : $LogFile"
Write-Host "  - 查看状态 : powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -Status"
Write-Host "  - 卸载任务 : powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -Unregister"
