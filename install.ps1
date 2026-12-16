param([switch]$SkipPlugin, [switch]$SubtitlesOnly, [string]$ModelArchive, [switch]$SkipASR)
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $python = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        & py -3 -m venv .venv
        if ($LASTEXITCODE) { throw 'Python venv creation failed (Python 3.10+ required)' }
    }
    & $python -m pip install -r requirements.txt
    if ($LASTEXITCODE) { throw 'Base dependency installation failed' }
    if ($SkipASR -and -not $SubtitlesOnly) {
        & $python -c @"
from media import ffmpeg, ContentError
try:
    ffmpeg()
except ContentError:
    raise SystemExit(1)
"@
        if ($LASTEXITCODE) {
            & $python -m pip install 'imageio-ffmpeg>=0.6,<1'
            if ($LASTEXITCODE) { throw 'Frame decoder installation failed.' }
        }
    } elseif (-not $SubtitlesOnly) {
        Write-Output 'Preparing local Chinese speech recognition for videos without subtitles...'
        & (Join-Path $PSScriptRoot 'install-asr.ps1') -ModelArchive $ModelArchive
    }
    & $python -m pip check
    if ($LASTEXITCODE) { throw 'Dependency check failed' }
    & $python prepare_marketplace.py
    if ($LASTEXITCODE) { throw 'Marketplace generation failed' }
    if (-not $SkipPlugin) {
        & codex plugin marketplace add (Resolve-Path .local-marketplace).Path
        if ($LASTEXITCODE) { throw 'Marketplace registration failed' }
        & codex plugin add biliread@biliread-local
        if ($LASTEXITCODE) { throw 'Plugin installation failed' }
    }
    Write-Output 'Base installation complete. Refresh the desktop MCP service when convenient.'
} finally { Pop-Location }
