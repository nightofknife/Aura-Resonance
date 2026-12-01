$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "../../..")).Path
$scope = Join-Path $repo ".pytest_tmp/freight-solver-native-build"
$temporary = (New-Item -ItemType Directory -Force -Path (Join-Path $scope "tmp")).FullName
$oldTemp = $env:TEMP
$oldTmp = $env:TMP
$oldTmpDir = $env:TMPDIR
Push-Location $repo
try {
    $env:TEMP = $temporary
    $env:TMP = $temporary
    $env:TMPDIR = $temporary
    $build = Join-Path $scope "build"
    $assets = Join-Path $repo "plans/resonance_pc/assets/freight_solver"
    cmake -S $PSScriptRoot -B $build -G "Visual Studio 17 2022" -A x64
    if ($LASTEXITCODE -ne 0) { throw "Freight solver configure failed" }
    cmake --build $build --config Release --parallel 2
    if ($LASTEXITCODE -ne 0) { throw "Freight solver build failed" }
    cmake --install $build --config Release --prefix $assets
    if ($LASTEXITCODE -ne 0) { throw "Freight solver staging failed" }
} finally {
    Pop-Location
    $env:TEMP = $oldTemp
    $env:TMP = $oldTmp
    $env:TMPDIR = $oldTmpDir
}
