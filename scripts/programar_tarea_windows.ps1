param(
    [ValidateSet("instalar", "estado", "ejecutar", "eliminar")]
    [string]$Accion = "estado",
    [string]$NombreTarea = "Itacamba-Reportes-Diario",
    [string]$Hora = "06:00",
    [bool]$ConSap = $true
)

$ErrorActionPreference = "Stop"
$RepoDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonExe = Join-Path $RepoDir ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = Join-Path $RepoDir "venv\Scripts\python.exe"
}
if (-not (Test-Path $PythonExe)) {
    throw "No se encontro entorno virtual Python en $RepoDir\.venv ni $RepoDir\venv."
}

$ArgsCli = if ($ConSap) { "main.py run-all --con-sap" } else { "main.py run-all" }

switch ($Accion) {
    "instalar" {
        $Action = New-ScheduledTaskAction -Execute $PythonExe -Argument $ArgsCli -WorkingDirectory $RepoDir
        $Trigger = New-ScheduledTaskTrigger -Daily -At $Hora
        $Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
        $Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)
        Register-ScheduledTask -TaskName $NombreTarea -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Description "Ejecucion diaria automatizada del bot Itacamba Reportes ($ArgsCli)" -Force | Out-Null
        Write-Host "[OK] Tarea '$NombreTarea' registrada diariamente a las $Hora -> $PythonExe $ArgsCli"
    }
    "estado" {
        Get-ScheduledTask -TaskName $NombreTarea -ErrorAction SilentlyContinue | Format-List TaskName, State, TaskPath
        Get-ScheduledTaskInfo -TaskName $NombreTarea -ErrorAction SilentlyContinue | Format-List LastRunTime, LastTaskResult, NextRunTime
    }
    "ejecutar" {
        Start-ScheduledTask -TaskName $NombreTarea
        Write-Host "[OK] Ejecucion manual disparada para '$NombreTarea'."
    }
    "eliminar" {
        Unregister-ScheduledTask -TaskName $NombreTarea -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "[OK] Tarea '$NombreTarea' eliminada."
    }
}
