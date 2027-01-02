[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)] [string]$Exe,
    [Parameter(Mandatory = $true)] [string]$OutputZip
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$executable = (Resolve-Path -LiteralPath $Exe).ProviderPath
if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw 'The native executable must be an existing file.'
}

$archive = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputZip)
if ([IO.Path]::GetExtension($archive) -ne '.zip') { throw 'The output must be a ZIP path.' }
$parent = [IO.Path]::GetDirectoryName($archive)
if (-not [IO.Directory]::Exists($parent)) { throw 'The ZIP output directory must already exist.' }
if (Test-Path -LiteralPath $archive) { throw 'The portable archive already exists.' }

Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$files = [ordered]@{
    'WorkTrace.exe' = $executable
    'README.md' = Join-Path $root 'docs/native-portable-readme.md'
    'LICENSE' = Join-Path $root 'LICENSE'
}

$temporary = Join-Path $parent ('.worktrace-portable-' + [Guid]::NewGuid().ToString('N') + '.tmp')
$ownedTemporary = $false
try {
    $stream = [IO.File]::Open($temporary, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
    $ownedTemporary = $true
    try {
        $zip = [IO.Compression.ZipArchive]::new($stream, [IO.Compression.ZipArchiveMode]::Create, $true)
        try {
            foreach ($entry in $files.GetEnumerator()) {
                [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                    $zip, $entry.Value, $entry.Key, [IO.Compression.CompressionLevel]::Optimal
                )
            }
        } finally {
            $zip.Dispose()
        }
    } finally {
        $stream.Dispose()
    }
    [IO.File]::Move($temporary, $archive)
    $ownedTemporary = $false
} finally {
    if ($ownedTemporary) { Remove-Item -LiteralPath $temporary -ErrorAction SilentlyContinue }
}

$hash = [Security.Cryptography.SHA256]::Create()
try {
    $stream = [IO.File]::OpenRead($archive)
    try {
        $digest = [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-', '')
    } finally {
        $stream.Dispose()
    }
} finally {
    $hash.Dispose()
}
[pscustomobject]@{ Path = $archive; SHA256 = $digest }
