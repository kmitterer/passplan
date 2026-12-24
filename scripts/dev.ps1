<#
.SYNOPSIS
  Windows equivalent of the Makefile targets.
.EXAMPLE
  ./scripts/dev.ps1 test
  ./scripts/dev.ps1 up
#>
param(
  [Parameter(Position = 0)]
  [ValidateSet('help', 'setup', 'lint', 'format', 'typecheck', 'test', 'openapi', 'diagrams', 'coverage-check',
               'acceptance', 'env', 'build', 'up', 'down', 'clean', 'logs', 'ps',
               'model-image', 'model-validate', 'model-validate-verbose')]
  [string]$Target = 'help'
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Image = if ($env:SYSML_IMAGE) { $env:SYSML_IMAGE } else { 'passplan-sysml-validator:0.64.0' }

# uv, Python and the uv cache live in .tools/ of the main checkout (shared by its worktrees),
# never in the user profile. Override with PASSPLAN_TOOLS_DIR. A copy without git history,
# such as a ZIP download, or a computer without git, uses .tools/ of this folder.
$MainCheckout = $Root
if ((Test-Path (Join-Path $Root '.git')) -and (Get-Command git -ErrorAction SilentlyContinue)) {
  $CommonDir = & git -C $Root rev-parse --path-format=absolute --git-common-dir
  if ($CommonDir) { $MainCheckout = Split-Path -Parent $CommonDir.Trim() }
}
$Tools = if ($env:PASSPLAN_TOOLS_DIR) { $env:PASSPLAN_TOOLS_DIR } else { Join-Path $MainCheckout '.tools' }
function Set-Default([string]$Name, [string]$Value) {
  if (-not [Environment]::GetEnvironmentVariable($Name)) { [Environment]::SetEnvironmentVariable($Name, $Value) }
}
Set-Default 'UV_CACHE_DIR' (Join-Path $Tools 'uv-cache')
Set-Default 'UV_PYTHON_INSTALL_DIR' (Join-Path $Tools 'python')
Set-Default 'UV_PYTHON_INSTALL_BIN' '0'
Set-Default 'UV_PYTHON_INSTALL_REGISTRY' '0'
Set-Default 'UV_PYTHON_PREFERENCE' 'only-managed'
$Uv = Join-Path $Tools 'venv/Scripts/uv.exe'
if (-not (Test-Path $Uv)) { $Uv = 'uv' }

$ComposeDir = Join-Path $Root 'deploy/compose'
$EnvFile = Join-Path $ComposeDir '.env'
$Compose = @('compose', '--env-file', $EnvFile, '-f', (Join-Path $ComposeDir 'docker-compose.yml'))

function Invoke-Checked([string]$Exe, [string[]]$ArgList) {
  # Native tools report progress on stderr; only the exit code means failure.
  $ErrorActionPreference = 'Continue'
  & $Exe @ArgList
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
function Invoke-Uv([string[]]$ArgList) {
  Push-Location $Root
  try { Invoke-Checked $Uv $ArgList } finally { Pop-Location }
}
function Initialize-Env {
  if (-not (Test-Path $EnvFile)) {
    Copy-Item (Join-Path $ComposeDir '.env.example') $EnvFile
    Write-Host "Created $EnvFile from .env.example (placeholder values; change them there)."
  }
}
function Invoke-Compose([string[]]$ArgList) { Initialize-Env; Invoke-Checked docker ($Compose + $ArgList) }
function Build-ModelImage { Invoke-Checked docker @('build', '-t', $Image, (Join-Path $Root 'tools/sysml')) }
function Test-Model([bool]$Verbose) {
  Build-ModelImage
  $runArgs = @('run', '--rm', '--read-only', '--tmpfs', '/tmp', '--network', 'none',
               '-v', "$(Join-Path $Root 'model'):/model:ro")
  if ($Verbose) { $runArgs += @('-e', 'SYSML_VALIDATE_VERBOSE=1') }
  Invoke-Checked docker ($runArgs + $Image)
}

switch ($Target) {
  'help' {
    @'
Targets:
  setup                   Install Python 3.13 and every dependency from the lockfile into .venv
  lint                    ruff lint and format check
  format                  Format the code with ruff
  typecheck               mypy (strict)
  test                    Unit and smoke tests (no Docker needed)
  openapi                 Write api/<app>.openapi.json from the code (a test fails when stale)
  diagrams                Write the docs drawn from the model: states, structure, activities, use cases, components, deployment (a test fails when stale)
  coverage-check          Every requirement has a test case; list test cases without a test
  acceptance              Acceptance tests against the running demo (up first)
  build                   Build the eight application images
  up                      Start the demo and wait until every container is healthy
  down                    Stop the demo (keeps the data volumes)
  clean                   Stop the demo and delete its data volumes
  logs                    Follow the logs of every container
  ps                      Show the containers and their health
  model-image             Build the SysML v2 validator image
  model-validate          Validate all model/*.sysml files
  model-validate-verbose  Validate and print the Pilot's full output
'@
  }
  'setup'          { Invoke-Uv @('sync', '--frozen') }
  'lint'           { Invoke-Uv @('run', '--frozen', 'ruff', 'check', '.'); Invoke-Uv @('run', '--frozen', 'ruff', 'format', '--check', '.') }
  'format'         { Invoke-Uv @('run', '--frozen', 'ruff', 'format', '.'); Invoke-Uv @('run', '--frozen', 'ruff', 'check', '--fix', '.') }
  'typecheck'      { Invoke-Uv @('run', '--frozen', 'mypy') }
  'test'           { Invoke-Uv @('run', '--frozen', 'pytest') }
  'openapi'        { Invoke-Uv @('run', '--frozen', 'python', 'tools/openapi/export_openapi.py') }
  'diagrams'       { Invoke-Uv @('run', '--frozen', 'python', 'tools/diagrams/model_diagrams.py') }
  'coverage-check' { Invoke-Uv @('run', '--frozen', 'python', 'tests/tools/coverage_check.py') }
  'acceptance'     { Invoke-Uv @('run', '--project', 'tests/acceptance', 'pytest', 'tests/acceptance') }
  'env'            { Initialize-Env }
  'build'          { Invoke-Compose @('build') }
  'up' {
    New-Item -ItemType Directory -Force (Join-Path $Root 'data/loads') | Out-Null
    Invoke-Compose @('up', '-d', '--build', '--wait', '--wait-timeout', '240')
  }
  'down'                   { Invoke-Compose @('down') }
  'clean'                  { Invoke-Compose @('down', '-v') }
  'logs'                   { Invoke-Compose @('logs', '-f', '--tail', '100') }
  'ps'                     { Invoke-Compose @('ps') }
  'model-image'            { Build-ModelImage }
  'model-validate'         { Test-Model $false }
  'model-validate-verbose' { Test-Model $true }
}
