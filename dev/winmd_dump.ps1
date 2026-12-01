param([string[]]$Names)
# Print WinRT interface GUIDs and method order (= vtable order after IInspectable's 6 slots) from Windows.UI.winmd
$path = "$env:WINDIR\System32\WinMetadata\Windows.UI.winmd"
$fs = [System.IO.File]::OpenRead($path)
$pe = New-Object System.Reflection.PortableExecutable.PEReader $fs
$md = [System.Reflection.Metadata.PEReaderExtensions]::GetMetadataReader($pe)
foreach ($h in $md.TypeDefinitions) {
    $td = $md.GetTypeDefinition($h)
    $name = $md.GetString($td.Name)
    $ns = $md.GetString($td.Namespace)
    if ($ns -ne 'Windows.UI.Composition' -or $Names -notcontains $name) { continue }
    $guid = ''
    foreach ($ca in $td.GetCustomAttributes()) {
        $attr = $md.GetCustomAttribute($ca)
        $ctor = $attr.Constructor
        if ($ctor.Kind -eq 'MemberReference') {
            $mr = $md.GetMemberReference([System.Reflection.Metadata.MemberReferenceHandle]$ctor)
            $parent = $md.GetTypeReference([System.Reflection.Metadata.TypeReferenceHandle]$mr.Parent)
            if ($md.GetString($parent.Name) -eq 'GuidAttribute') {
                $blob = $md.GetBlobBytes($attr.Value)
                $a = [BitConverter]::ToUInt32($blob, 2); $b = [BitConverter]::ToUInt16($blob, 6); $c = [BitConverter]::ToUInt16($blob, 8)
                $rest = ($blob[10..17] | ForEach-Object { $_.ToString('X2') }) -join ''
                $guid = '{0:X8}-{1:X4}-{2:X4}-{3}-{4}' -f $a, $b, $c, $rest.Substring(0, 4), $rest.Substring(4)
            }
        }
    }
    "== $name  $guid"
    $i = 6
    foreach ($mh in $td.GetMethods()) {
        $m = $md.GetMethodDefinition($mh)
        $ps = @(); foreach ($ph in $m.GetParameters()) { $p = $md.GetParameter($ph); if ($p.SequenceNumber -gt 0) { $ps += $md.GetString($p.Name) } }
        "   [$i] " + $md.GetString($m.Name) + '(' + ($ps -join ', ') + ')'; $i++
    }
}
$pe.Dispose(); $fs.Dispose()
