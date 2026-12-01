@echo off
REM SPDX-FileCopyrightText: Copyright (c) 2020-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
REM SPDX-License-Identifier: MIT

:: Set OMNI_REPO_ROOT early so `repo` bootstrapping can target the repository
:: root when writing out Python dependencies.
:: Use SETLOCAL and ENDLOCAL to constrain these variables to this batch file.
:: Keep delayed expansion off: nothing here uses !VAR!, and with it on cmd.exe
:: rewrites every `!` in PM_PACKAGES_ROOT and in the arguments forwarded below.
SETLOCAL DISABLEDELAYEDEXPANSION
set OMNI_REPO_ROOT="%~dp0"

:: Force Python's UTF-8 Mode (PEP 540) for every interpreter launched by repo_man.
:: Without this, text-mode open() defaults to the host's ANSI codepage
:: (e.g. cp932 on Japanese Windows, cp936 on Simplified Chinese, cp1252 on most
:: Western locales), which raises UnicodeDecodeError on any TOML/JSON/config file
:: containing bytes that aren't valid in that codepage. SETLOCAL above scopes this
:: to the lifetime of this batch invocation so we don't pollute the parent shell.
set PYTHONUTF8=1

:: Set Packman cache directory early if repo-cache.json is configured
:: so that the Packman Python version is not fetched from the web.
IF NOT EXIST "%~dp0repo-cache.json" goto :RepoCacheEnd

:: Read PM_PACKAGES_ROOT from repo-cache.json and make sure it is an absolute path (assume relative to the script directory).
:: Expand a leading ~ / ~user and %NAME%, $NAME and ${NAME} references the same way the
:: Python bootstrapper does (ntpath.expanduser + ntpath.expandvars), so both halves of the
:: bootstrap agree on the cache location. The value is never run as code: only environment
:: variables are looked up. As in ntpath, undefined variables, unclosed % and ${, and
:: '...' runs are left as written, and %% and $$ become % and $.
:: [char]37 and [char]39 spell % and ' so they need no batch or PowerShell escaping.
:: The file path reaches PowerShell through REPO_MAN_CACHE_FILE rather than inside a quoted
:: string, so a checkout path containing ' cannot break or inject into the command. As in
:: repo.sh, a missing or empty PM_PACKAGES_ROOT leaves PM_PACKAGES_ROOT unset.
:: A variable can be set but empty (e.g. from PowerShell 7). $env: and GetEnvironmentVariable
:: report it as undefined, so variables are read from GetEnvironmentVariables(), where it is
:: present with an empty value, as Python's os.environ sees it. A value that uses an empty
:: variable is refused with the bootstrapper's message before Packman starts: same names as
:: _empty_variables ($NAME as posixpath and ntpath read it, ${NAME}, %NAME%, and USERPROFILE
:: for a leading ~).
set "REPO_MAN_CACHE_FILE=%~dp0repo-cache.json"
set "REPO_MAN_CACHE_REFUSED="
for /f "usebackq tokens=*" %%i in (`powershell -NoProfile -Command "$p = (Get-Content -LiteralPath $env:REPO_MAN_CACHE_FILE -Raw | ConvertFrom-Json).PM_PACKAGES_ROOT; if (-not $p) { return }; $raw = $p; $sq = [char]39; $pc = [char]37; $all = [Environment]::GetEnvironmentVariables(); $get = { param($n) foreach ($k in $all.Keys) { if ($k -ieq $n) { return [string]$all[$k] } }; $null }; $names = @(); if ($p.StartsWith('~')) { $names += 'USERPROFILE' }; foreach ($r0 in @('\$([A-Za-z0-9_]+)|\$\{([^}]*)\}', ('\$([A-Za-z0-9_-]+)|\$\{([^}]*)\}|' + $pc + '([^' + $pc + ']+)' + $pc))) { foreach ($m in [regex]::Matches($p, $r0)) { foreach ($g in 1..3) { if ($m.Groups[$g].Success -and $m.Groups[$g].Value) { $names += $m.Groups[$g].Value } } } }; $own = @($names | Sort-Object -Unique | Where-Object { @('PM_PACKAGES_ROOT', 'PIP_CACHE_DIR', 'UV_CACHE_DIR', 'OMNI_REPO_ROOT', 'OM_PIP_CACHE', 'OM_UV_CACHE') -contains $_ }); $empty = @($names | Sort-Object -Unique | Where-Object { (& $get $_) -eq '' }); $h = & $get 'USERPROFILE'; if ($null -eq $h) { $hp = & $get 'HOMEPATH'; if ($null -ne $hp) { $h = [string](& $get 'HOMEDRIVE') + $hp } }; if ($null -ne $h -and $p -match '^~([^\\/]*)(.*)$') { $u = $Matches[1]; $r = $Matches[2]; if ($u -and $u -cne $env:USERNAME) { if ($env:USERNAME -cne [IO.Path]::GetFileName($h)) { $h = $null } else { $h = [IO.Path]::Combine([IO.Path]::GetDirectoryName($h), $u) } }; if ($null -ne $h) { $p = $h + $r } };$c = [char]37; $rx = ('{0}[^{0}]*{0}|{0}.*$|{1}{1}|{1}([^{1}]+){1}|{1}[^{1}]*$|\$\$|\$\{{([^}}]*)\}}|\$\{{.*$|\$([A-Za-z0-9_-]+)' -f [char]39, $c); $p = [regex]::Replace($p, $rx, { param($m) if ($m.Value -eq ($c + $c)) { return $c }; if ($m.Value -eq '$$') { return '$' }; $n = $null; foreach ($g in 1..3) { if ($m.Groups[$g].Success) { $n = $m.Groups[$g].Value } }; if (-not $n) { return $m.Value }; $e = & $get $n; if ($null -eq $e) { $m.Value } else { $e } }); $rooted = $p -match '^([A-Za-z]:|[\\/])'; if ($rooted) { $res = $p } else { $res = [IO.Path]::GetDirectoryName($env:REPO_MAN_CACHE_FILE) + [char]92 + $p }; $why = $null; if ($own.Count) { $why = 'uses ' + ($own -join ', ') + ', which repo_man sets itself while starting, so the value would resolve differently at each step. Use a path relative to the repository root, or a variable of your own.' } elseif ($empty.Count) { $one = $empty.Count -eq 1; $why = 'uses ' + ($empty -join ', ') + ', which ' + $(if ($one) { 'is' } else { 'are' }) + ' set but empty, so it would resolve to ' + $res + '. Set or unset ' + $(if ($one) { 'it' } else { 'them' }) + ', or change repo-cache.json.' } elseif ($rooted -and $p -notmatch '^([A-Za-z]:[\\/]|[\\/][\\/])') { $why = 'resolves to ' + $p + ', which depends on the current drive or directory. Use an absolute path, or one relative to the repository root.' }; if ($why) { [Console]::Error.WriteLine('repo-cache.json: PM_PACKAGES_ROOT (' + $sq + $raw + $sq + ') ' + $why); Write-Output 'refuse|'; return }; if ($rooted) { Write-Output ('absolute|' + $p) } else { Write-Output ('relative|' + $p) }"`) do (
    for /f "tokens=1,* delims=|" %%A in ("%%i") do (
        if /i "%%A" == "refuse" (
            set REPO_MAN_CACHE_REFUSED=1
        ) else if /i "%%A" == "relative" (
            set PM_PACKAGES_ROOT=%~dp0%%B
        ) else (
            set PM_PACKAGES_ROOT=%%B
        )
    )
)
if defined REPO_MAN_CACHE_REFUSED (
    ENDLOCAL
    exit /b 1
)

:RepoCacheEnd

call "%~dp0tools\packman\python.bat" "%~dp0tools\repoman\repoman.py" %*
if %errorlevel% neq 0 ( goto Error )

:Success
ENDLOCAL
exit /b 0

:Error
ENDLOCAL
exit /b %errorlevel%
