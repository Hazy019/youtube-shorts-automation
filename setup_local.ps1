# Local setup (run in PowerShell)
# Usage:  cd $env:TEMP\opencode\youtube-shorts-automation; powershell -ExecutionPolicy Bypass -File .\setup_local.ps1

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

# Python venv + deps (retry-friendly)
if (!(Test-Path ".\.venv\Scripts\python.exe")) {
  python -m venv .venv
}
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install --upgrade pip
# Install in smaller groups to survive flaky networks
& $py -m pip install --default-timeout 120 --retries 10 python-dotenv requests pydantic tenacity mutagen pydub boto3 edge-tts
& $py -m pip install --default-timeout 120 --retries 10 google-genai supabase
& $py -m pip install --default-timeout 120 --retries 10 google-api-python-client google-auth-oauthlib google-auth-httplib2 google-auth
& $py -m pip install --default-timeout 120 --retries 10 remotion-lambda
& $py -m pip install --default-timeout 120 --retries 10 -r requirements.txt

# Node/Remotion deps
Set-Location ".\hazy-remotion-cloud"
npm ci
npx remotion browser ensure
Set-Location $root

Write-Host "Setup complete. Next: copy .env.example to .env and fill values, then run: .\.venv\Scripts\python.exe tools\verify_apis.py"
