<#
.SYNOPSIS
  Windows equivalent of the Makefile targets.
.EXAMPLE
  ./scripts/dev.ps1 model-validate
#>
param(
  [Parameter(Position = 0)]
  [ValidateSet('help', 'model-image', 'model-validate', 'model-validate-verbose')]
  [string]$Target = 'help'
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Image = if ($env:SYSML_IMAGE) { $env:SYSML_IMAGE } else { 'passplan-sysml-validator:0.64.0' }

function Invoke-Checked([string]$Exe, [string[]]$ArgList) {
  & $Exe @ArgList
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
function Build-ModelImage { Invoke-Checked docker @('build', '-t', $Image, (Join-Path $Root 'tools/sysml')) }
function Test-Model([bool]$Verbose) {
  Build-ModelImage
  $runArgs = @('run', '--rm', '--read-only', '--tmpfs', '/tmp', '--network', 'none',
               '-v', "$(Join-Path $Root 'model'):/model:ro")
  if ($Verbose) { $runArgs += @('-e', 'SYSML_VALIDATE_VERBOSE=1') }
  Invoke-Checked docker ($runArgs + $Image)
}

switch ($Target) {
  'help'                   { 'Targets: model-image, model-validate, model-validate-verbose' }
  'model-image'            { Build-ModelImage }
  'model-validate'         { Test-Model $false }
  'model-validate-verbose' { Test-Model $true }
}
