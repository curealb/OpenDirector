param([Parameter(Mandatory)] [string] $Destination)
$ErrorActionPreference = 'Stop'
$name = 'ffmpeg-n6.1.2-21-gac60bc2bb0-win64-gpl-shared-6.1'
$url = "https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2025-01-31-12-58/$name.zip"
New-Item -ItemType Directory -Path $Destination | Out-Null
$archive = Join-Path $Destination 'media.zip'
curl.exe --fail --silent --show-error --location --retry 3 $url --output $archive
if ($LASTEXITCODE -ne 0) { throw 'FFmpeg download failed' }
if ((Get-FileHash $archive -Algorithm SHA256).Hash -ne '5d3974b72c7e0a1ce9d03da27da60195a7c9d51c74c2c1bf8103b143a2da3920') {
    throw 'Unexpected FFmpeg archive digest'
}
Expand-Archive -LiteralPath $archive -DestinationPath $Destination
Move-Item (Join-Path $Destination "$name/bin") (Join-Path $Destination 'bin')
Move-Item (Join-Path $Destination "$name/LICENSE.txt") (Join-Path $Destination 'bin/LICENSE.BtbN.txt')
