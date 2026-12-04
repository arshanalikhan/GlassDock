# Reads Windows' own per-network data usage history (what Settings > Data usage shows) for every network Windows
# remembers, day by day, and prints it as JSON: { "network": { "YYYY-MM-DD": [received, sent] } }.
# Run with Windows PowerShell 5.1 (it can call WinRT):  powershell -NoProfile -File dev\import_usage.ps1 [days, at most 59]
param([int]$Days = 59)   # Windows refuses 60 days or more
$null = [Windows.Networking.Connectivity.NetworkInformation, Windows.Networking.Connectivity, ContentType = WindowsRuntime]
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
function Await($op, [Type]$type) {
    $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result
}
$states = New-Object Windows.Networking.Connectivity.NetworkUsageStates
$states.Roaming = 'DoNotCare'; $states.Shared = 'DoNotCare'
$out = @{}
foreach ($p in [Windows.Networking.Connectivity.NetworkInformation]::GetConnectionProfiles()) {
    $name = $p.ProfileName
    if (-not $name -or $out.ContainsKey($name)) { continue }
    $perDay = @{}
    $end = [DateTimeOffset]::Now
    $start = [DateTimeOffset]::new([DateTime]::Today.AddDays(-$Days))
    try {
        $op = $p.GetNetworkUsageAsync($start, $end, [Windows.Networking.Connectivity.DataUsageGranularity]::PerDay, $states)
        $list = Await $op ([System.Collections.Generic.IReadOnlyList[Windows.Networking.Connectivity.NetworkUsage]])
    } catch { [Console]::Error.WriteLine("$name : " + $_.Exception.InnerException.Message + " " + $_); continue }
    $day = $start.Date
    foreach ($u in $list) {
        if ($u.BytesReceived -or $u.BytesSent) {
            $perDay[$day.ToString('yyyy-MM-dd')] = @([int64]$u.BytesReceived, [int64]$u.BytesSent)
        }
        $day = $day.AddDays(1)
    }
    if ($perDay.Count) { $out[$name] = $perDay }
}
$out | ConvertTo-Json -Depth 5 -Compress
