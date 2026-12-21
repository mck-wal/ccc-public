# CCC Windows portable uninstaller. Never run against a checkout. No recursion.
[CmdletBinding()]param([switch]$Preview,[switch]$InteractiveShell)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'

function Assert-CccPlain([string]$path) {
    $p=[IO.Path]::GetFullPath($path)
    if ($p -notmatch '^[A-Za-z]:\\' -or $p.Substring(2).Contains(':')) {throw "仅支持本机普通磁盘路径：$p"}
    while ($p) {
        try {
            if (([IO.File]::GetAttributes($p) -band [IO.FileAttributes]::ReparsePoint) -ne 0) {throw "链接或重解析路径，停止：$p"}
        } catch [IO.FileNotFoundException] {} catch [IO.DirectoryNotFoundException] {}
        $p=[IO.Path]::GetDirectoryName($p)
    }
}

function Get-CccHash([string]$p) {
    $f=[IO.File]::OpenRead($p)
    try {
        $h=[Security.Cryptography.SHA256]::Create()
        try {return [BitConverter]::ToString($h.ComputeHash($f)).Replace('-','').ToLowerInvariant()}
        finally {$h.Dispose()}
    } finally {$f.Dispose()}
}

function Get-CccFootprint([string]$base) {
    $base=[IO.Path]::GetFullPath($base).TrimEnd('\')
    Assert-CccPlain $base
    $p=$base
    while ($p) {
        if (Test-Path -LiteralPath (Join-Path $p '.git')) {throw '代码仓库不能自动卸载。'}
        $p=[IO.Path]::GetDirectoryName($p)
    }
    $mf=Join-Path $base 'ccc-package-manifest.json'
    Assert-CccPlain $mf
    if ((Get-Item -LiteralPath $mf).Length -gt 4MB) {throw '清单过大'}
    $m=ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($mf,[Text.Encoding]::UTF8))
    if ($m.product -cne 'CodexControlCenter' -or $m.format -ne 1 -or $m.version -notmatch '^\d+\.\d+\.\d+(?:\.\d+)?$' -or [IO.Path]::GetFileName($base) -notmatch '^CCC-\d+\.\d+\.\d+(?:\.\d+)?-win64$') {throw '目录与 CCC 发行清单不匹配。'}
    $allowed=@('CCC.exe','LICENSE.txt','USE-POLICY.md','launcher-source.cs','开始使用.txt','Uninstall-CCC.ps1','Uninstall-CCC.cmd')
    $required=@('CCC.exe','app/CCC.pyw','app/runtime/python.exe','app/runtime/pythonw.exe','app/ccc/uninstall_integrations.py','Uninstall-CCC.ps1','Uninstall-CCC.cmd')
    $owned=@{}; $dirs=@{}; $retained=@{}
    foreach ($kv in $m.files.PSObject.Properties) {
        $rel=$kv.Name
        if (($rel -notin $allowed -and $rel -notmatch '^(app/(?:ccc/|runtime/|assets/|CCC\.pyw$|package_verify\.py$)|Third-party-notices/)') -or $rel -match '[\\:"<>|?*\x00-\x1f]' -or $kv.Value -notmatch '^[a-fA-F0-9]{64}$') {throw "无效清单条目：$rel"}
        foreach ($part in $rel.Split('/')) {
            if (!$part -or $part -in @('.','..','.git') -or $part -match '[. ]$|^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)') {throw "不安全的发行路径：$rel"}
        }
        $p=[IO.Path]::GetFullPath((Join-Path $base $rel.Replace('/','\')))
        if (!$p.StartsWith($base+'\',[StringComparison]::OrdinalIgnoreCase) -or $owned.ContainsKey($p) -or $retained.ContainsKey($p)) {throw '越界或重复的路径'}
        Assert-CccPlain $p
        $dir=[IO.Path]::GetDirectoryName($p)
        while ($dir -ne $base) {$dirs[$dir]=$true; $dir=[IO.Path]::GetDirectoryName($dir)}
        if ([IO.File]::Exists($p) -and (Get-CccHash $p) -eq $kv.Value) {$owned[$p]=$kv.Value}
        elseif ($rel -in $required -or $rel.StartsWith('app/runtime/')) {throw "关键文件缺失或被修改，停止：$rel"}
        else {$retained[$p]='已修改或缺失，不删除'}
    }
    foreach ($rel in $required) {
        if (!$owned.ContainsKey((Join-Path $base $rel.Replace('/','\')))) {throw "缺少关键清单条目：$rel"}
    }
    $owned[$mf]=Get-CccHash $mf
    foreach ($dir in @($dirs.Keys)+@($base)) {
        if (![IO.Directory]::Exists($dir)) {continue}
        foreach ($item in [IO.Directory]::EnumerateFileSystemEntries($dir)) {
            if (!$owned.ContainsKey($item) -and !$dirs.ContainsKey($item) -and !$retained.ContainsKey($item)) {$retained[$item]='非发行文件，原位保留'}
        }
    }
    return [pscustomobject]@{Base=$base; Owned=$owned; Dirs=$dirs; Retained=$retained; Version=$m.version; Manifest=$mf}
}

function Remove-CccFootprint($plan) {
    $base=$plan.Base
    $files=@($plan.Owned.Keys | Where-Object {$_ -ne $plan.Manifest})
    $tail=@($files | Where-Object {[IO.Path]::GetFileName($_) -in @('Uninstall-CCC.ps1','Uninstall-CCC.cmd')})
    foreach ($p in @($files | Where-Object {$_ -notin $tail})+$tail+@($plan.Manifest)) {
        if (!$p.StartsWith($base+'\',[StringComparison]::OrdinalIgnoreCase)) {throw '越界文件路径'}
        Assert-CccPlain $p
        if ((Get-CccHash $p) -ne $plan.Owned[$p]) {throw "文件已变更，停止：$p"}
        [IO.File]::Delete($p)
    }
    foreach ($p in @($plan.Dirs.Keys | Sort-Object Length -Descending)+@($base)) {
        if ($p -ne $base -and !$p.StartsWith($base+'\',[StringComparison]::OrdinalIgnoreCase)) {throw '越界目录'}
        Assert-CccPlain $p
        if ([IO.Directory]::Exists($p) -and @([IO.Directory]::EnumerateFileSystemEntries($p)).Count -eq 0) {[IO.Directory]::Delete($p,$false)}
    }
}

function Get-CccLinks([string]$base,[string[]]$folders) {
    $ws=$null
    try {
        foreach ($dir in $folders) {
            if (!$dir) {continue}
            foreach ($name in @('CCC.lnk','Codex Control Center.lnk','CCC 控制中心.lnk','CodexControlCenter.lnk')) {
                $p=Join-Path $dir $name
                if (![IO.File]::Exists($p)) {continue}
                Assert-CccPlain $p
                if (!$ws) {$ws=New-Object -ComObject WScript.Shell}
                $s=$ws.CreateShortcut($p)
                try {
                    if ($s.TargetPath -ieq (Join-Path $base 'CCC.exe') -and $s.Arguments -cin @('','--tray')) {[pscustomobject]@{Path=$p; Hash=(Get-CccHash $p)}}
                } finally {if ([Runtime.InteropServices.Marshal]::IsComObject($s)){[void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($s)}}
            }
        }
    } finally {if ($ws -and [Runtime.InteropServices.Marshal]::IsComObject($ws)){[void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($ws)}}
}

function Invoke-CccUninstall([string]$base,[switch]$PreviewOnly) {
    $plan=Get-CccFootprint $base
    $python=Join-Path $plan.Base 'app/runtime/python.exe'
    $helper=Join-Path $plan.Base 'app/ccc/uninstall_integrations.py'
    $folders=@('DesktopDirectory','Programs','Startup' | ForEach-Object {[Environment]::GetFolderPath($_)})
    $links=@(Get-CccLinks $plan.Base $folders)
    Write-Host "CCC $($plan.Version) 卸载预览（尚未修改）"
    Write-Host "程序：$($plan.Base)；$($plan.Owned.Count) 个已校验文件"
    foreach ($p in $plan.Retained.Keys) {Write-Host "$($plan.Retained[$p])：$p"}
    foreach ($l in $links) {Write-Host "本版快捷方式：$($l.Path)"}
    & $python -I -B -S $helper preview
    if ($LASTEXITCODE) {Write-Warning '部分项目未能核实，不会强制删除。'}
    Write-Host '默认保留 CCC 的统计、预约、设置、雷达记录及内部备份。不会删除 Codex、会话、外部备份或导出。'
    if ($PreviewOnly) {return}
    $choice=Read-Host '1 卸载并保留数据（推荐）；2 同时清除各 CCC 版本共享的已识别数据；直接回车取消'
    if ($choice -notin @('1','2')) {Write-Host '已取消。';return}
    if ($choice -eq '2' -and (Read-Host '如果其他版本仍使用这些记录，请取消。永久删除请输入 DELETE CCC DATA') -cne 'DELETE CCC DATA') {Write-Host '已取消。';return}
    $created=$false
    $guard=[Threading.Mutex]::new($false,'Local\CCC.ControlCenter.v01',[ref]$created)
    try {
        if (!$created) {throw 'CCC 正在运行。请从托盘正常退出所有 CCC，再重试。未删除任何文件。'}
        $plan=Get-CccFootprint $base
        $mode=if ($choice -eq '2') {'purge'} else {'keep'}
        & $python -I -B -S $helper $mode
        if ($LASTEXITCODE) {throw '部分集成或数据未能核实，已保留程序供重试。'}
        foreach ($l in @(Get-CccLinks $plan.Base $folders)) {
            if ($links | Where-Object {$_.Path -ieq $l.Path -and $_.Hash -eq $l.Hash}) {
                Assert-CccPlain $l.Path
                if ($l.Hash -eq (Get-CccHash $l.Path)) {[IO.File]::Delete($l.Path)}
            }
        }
        Set-Location -LiteralPath ([IO.Path]::GetTempPath())
        [Environment]::CurrentDirectory=[IO.Path]::GetTempPath()
        Remove-CccFootprint $plan
        Write-Host ('程序已卸载。'+$(if ($choice -eq '1') {'用户数据已保留。'} else {'已清除已确认的本地数据。'}))
        if ([IO.Directory]::Exists($plan.Base)) {Write-Host "下载后添加或修改的文件仍在：$($plan.Base)"}
    } finally {$guard.Dispose()}
}
if ($MyInvocation.InvocationName -ne '.') {
    $result=0
    try {Invoke-CccUninstall $PSScriptRoot -PreviewOnly:$Preview}
    catch {Write-Error -ErrorAction Continue ('卸载未完成：'+$_.Exception.Message);$result=1}
    if ($InteractiveShell) {[void](Read-Host '按回车关闭')}
    exit $result
}
