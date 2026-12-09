$ErrorActionPreference = 'Stop'
$repositoryRoot = Split-Path -Parent $PSScriptRoot
$sourceDirectory = Split-Path -Parent $repositoryRoot
$destinationDirectory = Join-Path $repositoryRoot 'docs'
$documentNames = @(
    '한통_개발문서.md',
    '한통_발표용_계획서.md',
    '한통_가상데이터_계획.md',
    '한통_GPT인계가이드.md'
)

$sourceFiles = foreach ($name in $documentNames) {
    $path = Join-Path $sourceDirectory $name
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "기준 문서 원본을 찾을 수 없습니다. $path"
    }
    $path
}

New-Item -ItemType Directory -Path $destinationDirectory -Force | Out-Null
foreach ($path in $sourceFiles) {
    $destination = Join-Path $destinationDirectory (Split-Path -Leaf $path)
    Copy-Item -LiteralPath $path -Destination $destination -Force
}
Write-Output ("기준 문서 {0}개를 원본에서 덮어썼습니다." -f $sourceFiles.Count)
