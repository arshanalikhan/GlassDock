# Turns the Bluetooth or Wi-Fi radio on or off, the way Windows' own Quick Settings tiles do, and prints its state after.
# Run with Windows PowerShell 5.1 (it can call WinRT):  powershell -NoProfile -File dev\bt_radio.ps1 on|off|state [WiFi]
param([ValidateSet('on', 'off', 'state')][string]$Want = 'state', [ValidateSet('Bluetooth', 'WiFi')][string]$Kind = 'Bluetooth')
$null = [Windows.Devices.Radios.Radio, Windows.System.Devices, ContentType = WindowsRuntime]
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
function Await($op, [Type]$type) {
    $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result
}
function Get-Radio {
    $all = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
    $all | Where-Object { $_.Kind -eq $Kind } | Select-Object -First 1
}
$radio = Get-Radio
if (-not $radio) { 'none'; exit }
if ($Want -ne 'state') {
    $access = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
    if ($access -ne 'Allowed') { "denied: $access"; exit }
    $target = if ($Want -eq 'on') { [Windows.Devices.Radios.RadioState]::On } else { [Windows.Devices.Radios.RadioState]::Off }
    $null = Await ($radio.SetStateAsync($target)) ([Windows.Devices.Radios.RadioAccessStatus])
    $radio = Get-Radio
}
$radio.State.ToString().ToLower()
