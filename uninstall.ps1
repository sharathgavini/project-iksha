# Removes Project Iksha for the current Windows user: its folder, the desktop icon and the entry in your own PATH.
# The catalogue stays, with all clips and decisions. Photos and videos are not touched.
# For tests: IKSHA_YES=1 answers the question with yes.

function Remove-ProjectIksha {
    $ErrorActionPreference = 'Stop'
    $place = Join-Path $env:LOCALAPPDATA 'Programs\project-iksha'
    $old = "$place.old"
    $icon = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Project Iksha.cmd'
    $state = Join-Path $env:LOCALAPPDATA 'iksha'
    if ($env:IKSHA_STATE) { $state = $env:IKSHA_STATE }

    $found = @($place, $old | Where-Object { Test-Path -LiteralPath $_ })
    if (-not $found) { throw "Project Iksha is not installed here: $place" }
    $inside = Get-ChildItem -LiteralPath $found -Recurse -Force -Filter 'catalogue.iksha.db' | Select-Object -First 1
    if ($inside) {
        throw "Nothing was removed, because a catalogue is inside the program folder. Move it first: $($inside.FullName)"
    }
    # An icon that opens another Iksha stays. The own one also knows where its catalogue is. In a .cmd file, % is written twice.
    $own = $false
    if (Test-Path -LiteralPath $icon) {
        $text = [IO.File]::ReadAllText($icon)
        $own = $text.Contains('Made by: iksha shortcut') -and $text.Contains("$place\".Replace('%', '%%'))
        if ($own -and $text -match '--state "([^"]*)" start') { $state = $Matches[1].Replace('%%', '%') }
    }

    Write-Host 'This removes Project Iksha.'
    Write-Host ''
    Write-Host "  Removed  $place"
    if ($own) { Write-Host '           the icon on your desktop' }
    Write-Host '           the command iksha in your own PATH'
    Write-Host "  Stays    $state"
    Write-Host '           Your catalogue with all clips and decisions. The picture model and FFmpeg are there too.'
    Write-Host ''
    Write-Host 'Your photos and videos are not touched.'
    if (-not $env:IKSHA_YES) {
        if ((Read-Host 'Remove? Type yes') -notin 'y', 'yes') { Write-Host 'Nothing was removed.'; return }
    }

    # Windows does not rename a folder with a running program. So either everything can go, or nothing was touched.
    if (Test-Path -LiteralPath $place) {
        if (Test-Path -LiteralPath $old) { & cmd.exe /d /c rd /s /q $old }
        try { [IO.Directory]::Move($place, $old) }
        catch { throw 'Nothing was removed, because Iksha is open. Close its window and try again.' }
    }
    if ($own) { Remove-Item -LiteralPath $icon }

    # Read without filling in variables such as %USERPROFILE%, so that the other entries stay as they are.
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
    $path = $key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    $kept = @($path -split ';' | Where-Object { $_.TrimEnd('\') -ne "$place\bin" }) -join ';'
    if ($kept -ne $path) {
        $key.SetValue('Path', $kept, $key.GetValueKind('Path'))
        [Environment]::SetEnvironmentVariable('IKSHA_REMOVED', $null, 'User')  # Tells Windows that something changed.
    }
    $key.Close()

    & cmd.exe /d /c rd /s /q $old  # It removes links inside the folder without following them.
    if (Test-Path -LiteralPath $old) { throw "This folder could not be removed completely. Try again later: $old" }
    Write-Host ''
    Write-Host "Project Iksha is removed. If you do not need your catalogue any more, delete this folder yourself: $state"
}

# The last line, so that nothing runs if the download of this file was cut off.
Remove-ProjectIksha
