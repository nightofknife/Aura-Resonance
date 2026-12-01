#requires -Version 7.0
[CmdletBinding()]
param(
    [string]$Python = $env:AURA_WPF_PYTHON,
    [string]$Dotnet,
    [ValidateSet('Debug', 'Release')]
    [string]$Configuration = 'Debug'
)

$ErrorActionPreference = 'Stop'
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$project = Join-Path $repoRoot 'desktop/Aura.Wpf/Aura.Wpf.csproj'

if ([string]::IsNullOrWhiteSpace($Python)) {
    $Python = Join-Path $repoRoot '.venv/Scripts/python.exe'
}
$Python = [IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($Python), $repoRoot)
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw "Python runtime not found at $Python. Run scripts/setup_dev_environment.ps1 or pass -Python."
}

if ([string]::IsNullOrWhiteSpace($Dotnet)) {
    $localSdk = Join-Path $repoRoot '.runtime-tools/dotnet-wpf/dotnet.exe'
    $pathSdk = Get-Command dotnet -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    $candidates = @($pathSdk.Source, $localSdk)
} else {
    $candidates = @([IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($Dotnet), $repoRoot))
}

$selectedSdk = $null
foreach ($candidate in $candidates) {
    if (-not $candidate -or -not (Test-Path -LiteralPath $candidate -PathType Leaf)) {
        continue
    }
    $sdks = & $candidate --list-sdks
    $supportsProject = $sdks | Where-Object {
        $_ -match '^(\d+)\.' -and [int]$Matches[1] -ge 10
    } | Select-Object -First 1
    if ($LASTEXITCODE -eq 0 -and $supportsProject) {
        $selectedSdk = $candidate
        break
    }
}

if (-not $selectedSdk) {
    throw 'A .NET 10 SDK is required. Add dotnet to PATH, place it under .runtime-tools/dotnet-wpf, or pass -Dotnet.'
}

$previousRoot = $env:AURA_WPF_ROOT
$previousPython = $env:AURA_WPF_PYTHON
$previousDotnetRoot = $env:DOTNET_ROOT
Push-Location -LiteralPath $repoRoot
try {
    $env:AURA_WPF_ROOT = $repoRoot
    $env:AURA_WPF_PYTHON = $Python
    $env:DOTNET_ROOT = Split-Path -Parent $selectedSdk
    & $selectedSdk run --project $project --configuration $Configuration
    $exitCode = $LASTEXITCODE
} finally {
    $env:AURA_WPF_ROOT = $previousRoot
    $env:AURA_WPF_PYTHON = $previousPython
    $env:DOTNET_ROOT = $previousDotnetRoot
    Pop-Location
}

exit $exitCode
