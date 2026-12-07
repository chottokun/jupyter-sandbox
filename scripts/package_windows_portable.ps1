param(
    [string]$StageDir = "portable-stage",
    [string]$ReleaseDir = "src-tauri/target/release"
)

$ErrorActionPreference = "Stop"

if (Test-Path $StageDir) {
    Remove-Item -Recurse -Force $StageDir
}
New-Item -ItemType Directory -Path $StageDir | Out-Null

$exePath = Join-Path $ReleaseDir "jupyter-sandbox.exe"
if (-not (Test-Path $exePath)) {
    throw "Missing release binary: $exePath"
}
Copy-Item $exePath -Destination $StageDir

Get-ChildItem -Path $ReleaseDir -Filter "*.dll" -File | ForEach-Object {
    Copy-Item $_.FullName -Destination $StageDir
}

$bundledLite = Join-Path $ReleaseDir "jupyterlite"
if (Test-Path $bundledLite) {
    Write-Host "resources: using $bundledLite"
    Copy-Item $bundledLite -Destination (Join-Path $StageDir "jupyterlite") -Recurse
} elseif (Test-Path "jupyterlite") {
    Write-Host "resources: fallback to repo jupyterlite"
    Copy-Item "jupyterlite" -Destination (Join-Path $StageDir "jupyterlite") -Recurse
} else {
    throw "Missing jupyterlite resources in both $bundledLite and ./jupyterlite"
}

Copy-Item "build/portable/portable.marker" -Destination $StageDir
Copy-Item "build/portable/README.txt" -Destination $StageDir
Copy-Item "build/win-extras/01_同梱ライブラリと使い方.txt" -Destination $StageDir

$requiredFiles = @(
    (Join-Path $StageDir "jupyter-sandbox.exe"),
    (Join-Path $StageDir "jupyterlite/lab/index.html"),
    (Join-Path $StageDir "jupyterlite/jupyter-lite.json"),
    (Join-Path $StageDir "portable.marker"),
    (Join-Path $StageDir "README.txt"),
    (Join-Path $StageDir "01_同梱ライブラリと使い方.txt")
)

foreach ($file in $requiredFiles) {
    if (-not (Test-Path $file)) {
        throw "Portable stage verification failed: missing $file"
    }
}

& node scripts/prune_jupyterlite.js --check --dir (Join-Path $StageDir "jupyterlite")
if ($LASTEXITCODE -ne 0) {
    throw "Portable stage verification failed: unwanted or missing files in jupyterlite"
}

Write-Host "Portable stage assembled and verified at $StageDir"
