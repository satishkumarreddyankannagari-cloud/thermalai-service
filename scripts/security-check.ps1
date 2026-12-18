[CmdletBinding()]
param(
    [ValidateSet('full','staged','test')][string]$Mode = 'full',
    [string]$Target = 'origin/development',
    [switch]$RequireClean
)
$ErrorActionPreference = 'Stop'
Push-Location (Join-Path $PSScriptRoot '..')
try {
    $arguments = @('scripts/security_check.py', '--mode', $Mode, '--target', $Target)
    if ($RequireClean) { $arguments += '--require-clean' }
    & python @arguments
    $exitCode = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $exitCode
