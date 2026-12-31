<#
Build the Windows application with PyInstaller.

Usage (from the repository root):
    .\scripts\build_exe.ps1 -OneFile   # dist\SlideViewer.exe (single portable file)
    .\scripts\build_exe.ps1            # dist\SlideViewer\SlideViewer.exe (onedir)
    .\scripts\build_exe.ps1 -Zip       # onedir + dist\SlideViewer-win64.zip

Requires PyInstaller in .venv (or on PATH):
    .\.venv\Scripts\python.exe -m pip install pyinstaller
#>
param(
    [switch]$OneFile,
    [switch]$Zip
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    $py = "python"
}

Push-Location $root
$work = Join-Path $env:TEMP "slideviewer_pyinstaller"
$stage = Join-Path $work "dist"
try {
    $pyiArgs = @(
        "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
        "--name", "SlideViewer",
        "--workpath", $work, "--specpath", $work, "--distpath", $stage
    )
    if ($OneFile) {
        $pyiArgs += "--onefile"
    }
    $icon = Join-Path $root "slideviewer\assets\icon.ico"
    if (Test-Path $icon) {
        $pyiArgs += @("--icon", $icon)
    }
    $pyiArgs += @(
        # imagecodecs loads its .pyd codecs dynamically via __getattr__;
        # without collect-all compressed TIFF/SVS slides fail to decode
        # inside the frozen app (uncompressed slides still work).
        "--collect-all", "imagecodecs",
        "--exclude-module", "tkinter",
        "--exclude-module", "_tkinter",
        "--exclude-module", "pytest",
        "--exclude-module", "pygments",
        "--exclude-module", "setuptools",
        "SlideViewer.py"
    )
    # PyInstaller writes progress/warnings to stderr; Windows PowerShell 5.1
    # turns redirected native stderr into a terminating error under "Stop".
    $prevErrorAction = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $py @pyiArgs
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prevErrorAction
    if ($code -ne 0) {
        throw "PyInstaller failed with exit code $code"
    }

    # Legacy intermediate build\SlideViewer\SlideViewer.exe (PyInstaller < this
    # script's temp workpath) is NOT runnable on its own; remove it if unlocked.
    $buildDir = Join-Path $root "build"
    if (Test-Path $buildDir) {
        Remove-Item $buildDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    $spec = Join-Path $root "SlideViewer.spec"
    if (Test-Path $spec) { Remove-Item $spec -Force -ErrorAction SilentlyContinue }

    $distDir = Join-Path $root "dist"
    if (-not (Test-Path $distDir)) {
        New-Item -ItemType Directory -Path $distDir | Out-Null
    }

    if ($OneFile) {
        $built = Join-Path $stage "SlideViewer.exe"
        if (-not (Test-Path $built)) {
            throw "Build finished without $built"
        }
        $exe = Join-Path $distDir "SlideViewer.exe"
        try {
            Copy-Item $built $exe -Force
        }
        catch {
            # The previous build is still running: keep the new build usable.
            $exe = Join-Path $distDir "SlideViewer-new.exe"
            Copy-Item $built $exe -Force
            Write-Warning "SlideViewer.exe is in use; new build saved as $exe"
        }
        $oldNew = Join-Path $distDir "SlideViewer-new.exe"
        # Only clear a previous fallback when the normal copy succeeded; when
        # SlideViewer.exe is in use, $exe is that new build and must be kept.
        if ($exe -ne $oldNew -and (Test-Path $oldNew)) {
            Remove-Item $oldNew -Force -ErrorAction SilentlyContinue
        }
        # Ship third-party notices/licenses next to the portable exe.
        $licDest = Join-Path $distDir "licenses"
        if (Test-Path $licDest) { Remove-Item $licDest -Recurse -Force }
        New-Item -ItemType Directory -Path $licDest | Out-Null
        Copy-Item (Join-Path $root "LICENSE"), (Join-Path $root "NOTICE"), (Join-Path $root "THIRD_PARTY_NOTICES.md") $licDest
        Copy-Item (Join-Path $root "THIRD_PARTY_LICENSES") $licDest -Recurse
        Write-Host ("Built {0} ({1:N1} MB)" -f $exe, ((Get-Item $exe).Length / 1MB))
    }
    else {
        $builtDir = Join-Path $stage "SlideViewer"
        if (-not (Test-Path (Join-Path $builtDir "SlideViewer.exe"))) {
            throw "Build finished without $builtDir\SlideViewer.exe"
        }
        $destDir = Join-Path $distDir "SlideViewer"
        if (Test-Path $destDir) {
            Remove-Item $destDir -Recurse -Force
        }
        Move-Item $builtDir $destDir
        # Ship third-party notices/licenses inside the onedir distribution.
        $licDest = Join-Path $destDir "licenses"
        New-Item -ItemType Directory -Path $licDest -Force | Out-Null
        Copy-Item (Join-Path $root "LICENSE"), (Join-Path $root "NOTICE"), (Join-Path $root "THIRD_PARTY_NOTICES.md") $licDest
        Copy-Item (Join-Path $root "THIRD_PARTY_LICENSES") $licDest -Recurse
        $exe = Join-Path $destDir "SlideViewer.exe"
        $bytes = (Get-ChildItem $destDir -Recurse -File |
            Measure-Object Length -Sum).Sum
        Write-Host ("Built {0} ({1:N1} MB folder)" -f $exe, ($bytes / 1MB))

        if ($Zip) {
            $zipPath = Join-Path $distDir "SlideViewer-win64.zip"
            if (Test-Path $zipPath) { Remove-Item $zipPath -Force }
            Compress-Archive -Path (Join-Path $destDir "*") -DestinationPath $zipPath
            Write-Host ("Archive {0} ({1:N1} MB)" -f $zipPath, ((Get-Item $zipPath).Length / 1MB))
        }
    }
}
finally {
    if (Test-Path $work) {
        Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
    }
    Pop-Location
}
