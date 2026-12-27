# Installs Project Iksha for the current Windows user. It needs no administrator rights.
# It only uses one folder, a desktop icon and one entry in your own PATH. Running it again updates Iksha.
# For tests: IKSHA_YES=1 answers every question with yes, IKSHA_SOURCE installs another version.

function Install-ProjectIksha {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'  # The progress bar makes downloads many times slower.
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $source = 'https://github.com/sharathgavini/project-iksha/archive/refs/heads/claude/hopeful-ramanujan-e8auqz.zip'
    if ($env:IKSHA_SOURCE) { $source = $env:IKSHA_SOURCE }
    $uvUrl = 'https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-pc-windows-msvc.zip'
    $uvHash = '4599E5FCAB7F4EB1C1524C2EAD0A95F825971B5D32015CDC22477193B4B7E27F'
    $place = Join-Path $env:LOCALAPPDATA 'Programs\project-iksha'

    if (-not [Environment]::Is64BitOperatingSystem) { throw 'Project Iksha needs 64-bit Windows.' }
    Write-Host 'This installs Project Iksha for you, without administrator rights.'
    Write-Host ''
    Write-Host "  Goes to    $place"
    Write-Host '  Downloads  about 60 MB: Iksha and its own Python. Setup asks separately before it gets more.'
    Write-Host '  Also       an icon on your desktop, and the command iksha in your own PATH'
    Write-Host ''
    Write-Host 'Your photos and videos are never changed, moved or sent anywhere.'
    if (-not $env:IKSHA_YES) {
        if ((Read-Host 'Install? Type yes') -notin 'y', 'yes') { Write-Host 'Nothing was installed.'; return }
    }

    New-Item -ItemType Directory -Force $place | Out-Null
    $uv = Join-Path $place 'uv.exe'
    $zip = Join-Path $place 'uv.zip'
    Invoke-WebRequest -UseBasicParsing -Uri $uvUrl -OutFile $zip
    if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne $uvHash) {
        Remove-Item $zip
        throw 'A download was not the expected file, so it was deleted. Try again later.'
    }
    Expand-Archive $zip $place -Force
    Remove-Item $zip

    # Everything stays in this one folder, also the Python. The variables end with this installation.
    $settings = @{
        UV_TOOL_DIR = "$place\tools"; UV_TOOL_BIN_DIR = "$place\bin"; UV_PYTHON_INSTALL_DIR = "$place\python"
        UV_CACHE_DIR = "$place\cache"; UV_NO_CONFIG = '1'; UV_PYTHON_PREFERENCE = 'only-managed'
        UV_PYTHON_NO_REGISTRY = '1'; UV_PYTHON_INSTALL_BIN = '0'
    }
    $before = @{}
    foreach ($name in $settings.Keys) {
        $before[$name] = [Environment]::GetEnvironmentVariable($name)
        [Environment]::SetEnvironmentVariable($name, $settings[$name])
    }
    try {
        & $uv tool install --quiet --force --reinstall --python 3.12.16 "project-iksha @ $source"
        if ($LASTEXITCODE) { throw 'Iksha could not be installed. If it is open, close it and try again.' }
        & $uv tool update-shell --quiet
        & $uv cache clean --quiet
    } finally {
        foreach ($name in $before.Keys) { [Environment]::SetEnvironmentVariable($name, $before[$name]) }
    }

    $iksha = Join-Path $place 'bin\iksha.exe'
    & $iksha shortcut --new
    if ($LASTEXITCODE) { Write-Host 'The icon was not made. You can start Iksha with: iksha start' }
    Write-Host ''
    if ($env:IKSHA_YES) { & $iksha setup --yes } else { & $iksha setup }
    if ($LASTEXITCODE) { Write-Host 'Setup did not finish. Iksha works without it. To try again, run: iksha setup' }
    Write-Host ''
    Write-Host 'Project Iksha is installed. Double-click "Project Iksha" on your desktop,'
    Write-Host 'or open a new window and run: iksha start'
    Write-Host ''
    Write-Host 'To update: close Iksha and run this installation again. To remove Iksha, which keeps your catalogue:'
    Write-Host 'irm https://raw.githubusercontent.com/sharathgavini/project-iksha/claude/hopeful-ramanujan-e8auqz/uninstall.ps1 | iex'
}

# The last line, so that nothing runs if the download of this file was cut off.
Install-ProjectIksha
