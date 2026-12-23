@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
title Tutor Radar - VPS
echo Tutor Radar   /   Ubuntu 24.04, Debian 12-13
echo При первом запуске будет установлен парсер. Для входа подготовьте SSH-ключ или пароль VPS.
powershell.exe -NoLogo -NoProfile -Command "$ErrorActionPreference='Stop'; $server=(Read-Host 'VPS (IP или user@host)').Trim(); if ($server -notmatch '^(?:[A-Za-z_][A-Za-z0-9_.-]*@)?[A-Za-z0-9][A-Za-z0-9.-]*$') {throw 'Введите IPv4 или имя хоста без пробелов'}; if (!$server.Contains('@')) {$server='root@'+$server}; $port=(Read-Host 'SSH-порт (Enter = 22)').Trim(); if (!$port) {$port='22'}; if ($port -notmatch '^[0-9]{1,5}$' -or [int]$port -lt 1 -or [int]$port -gt 65535) {throw 'Неверный порт'}; $remote='set -e; umask 077; s=; if [ $(id -u) != 0 ]; then s=sudo; fi; if [ -x /usr/local/sbin/tutor-vps ]; then exec $s /usr/local/sbin/tutor-vps; fi; if ! command -v apt-get >/dev/null || [ ! -d /run/systemd/system ]; then echo Ubuntu-24.04-or-Debian-12-13-with-systemd-required; exit 1; fi; if ! command -v git >/dev/null; then $s apt-get update; $s apt-get install -y --no-install-recommends git ca-certificates; fi; d=$(mktemp -d /tmp/tutor-radar.XXXXXXXX); cd $d; git init -q; git fetch --quiet --depth=1 https://github.com/frauq/tutor-radar-member.git 74504b9101df4a1a3aaa9b22f58b96280e93db03; git -c advice.detachedHead=false checkout -q --detach FETCH_HEAD; test $(git rev-parse HEAD) = 74504b9101df4a1a3aaa9b22f58b96280e93db03; exec $s bash ./vps.sh install'; & ssh.exe -tt -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -L '127.0.0.1:16080:127.0.0.1:16080' -p $port $server $remote; exit $LASTEXITCODE"
set "rc=%errorlevel%"
if not "%rc%"=="0" echo Подключение или установка не завершены. Проверьте сообщение выше и запустите файл повторно.
pause
exit /b %rc%
