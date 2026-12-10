param([string]$ModelArchive)
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Run install.ps1 first.' }
& $python -m pip install 'vosk==0.3.45' 'imageio-ffmpeg>=0.6,<1'
if ($LASTEXITCODE) { throw 'Optional ASR package installation failed.' }
$modelArgs = @('install-model')
if ($ModelArchive) { $modelArgs += @('--archive', $ModelArchive) }
& $python (Join-Path $PSScriptRoot 'manage.py') @modelArgs
if ($LASTEXITCODE) { throw 'Model download or verification failed. Rerun install.ps1 to retry, or use install.ps1 -SubtitlesOnly to use subtitles without the model.' }
Write-Output 'ASR installed. Eligible anonymous videos can now fall back to local ASR. BILIREAD_ASR=0 disables automatic fallback.'
