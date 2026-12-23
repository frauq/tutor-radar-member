#!/bin/bash
# Debian 12 / Ubuntu 24.04. Administrator installs the service. The parser runs as tutor-radar.
set -Eeuo pipefail
umask 077
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
app=/opt/tutor-radar
data=/var/lib/tutor-radar
account=tutor-radar
unit=tutor-radar.service
python=$app/.venv/bin/python
config=$app/member.env
tool=/usr/local/sbin/tutor-vps

fail() { printf 'Ошибка. %s\n' "$*" >&2; exit 1; }
as_radar() {
    runuser -u "$account" -- env -i HOME="$data" USER="$account" LOGNAME="$account" \
        PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 TERM=xterm-256color \
        MEMBER_DATA="$data/member-data" "$@"
}
radar() { as_radar "$python" -B -u -X utf8 "$app/member_radar.py" "$@"; }

# This function only runs inside the temporary X server as the service account.
screen_login() {
    [[ $(id -un) == "$account" && -n ${DISPLAY:-} ]] || fail 'Нет дисплея рабочего пользователя.'
    tmp=$(mktemp -d)
    vnc_pid='' web_pid=''
    close_screen() {
        trap - EXIT HUP INT TERM
        if [[ -n $web_pid ]]; then kill "$web_pid" 2>/dev/null || :; fi
        if [[ -n $vnc_pid ]]; then kill "$vnc_pid" 2>/dev/null || :; fi
        rm -f -- "$tmp/password" "$tmp/vnc.log" "$tmp/web.log"
        rmdir -- "$tmp" 2>/dev/null || :
    }
    trap close_screen EXIT
    trap 'exit 1' HUP INT TERM
    "$python" -c 'import secrets,string; print("".join(secrets.choice(string.ascii_letters+string.digits) for _ in range(8)))' > "$tmp/password"
    x11vnc -display "$DISPLAY" -localhost -listen 127.0.0.1 -no6 -rfbport 15990 \
        -noremote -forever -shared -passwdfile "$tmp/password" >"$tmp/vnc.log" 2>&1 &
    vnc_pid=$!
    sleep 1
    kill -0 "$vnc_pid" 2>/dev/null || fail 'Не запустился x11vnc. Проверьте порт 15990.'
    websockify --web=/usr/share/novnc 127.0.0.1:16080 127.0.0.1:15990 >"$tmp/web.log" 2>&1 &
    web_pid=$!
    sleep 2
    kill -0 "$web_pid" 2>/dev/null || fail 'Не запустился noVNC. Проверьте порт 16080.'
    printf '\nОткройте на своём ПК в браузере\nhttp://127.0.0.1:16080/vnc.html?autoconnect=1&resize=scale\n'
    printf 'Разовый пароль окна входа    %s\n' "$(cat "$tmp/password")"
    printf 'Войдите по очереди в ВК и MAX. На каждую сеть даётся 10 минут.\n'
    "$python" -B -u -X utf8 "$app/member_radar.py" --vps-login
}

install_app() {
    local source file
    source=$(cd -- "$(dirname -- "$0")" && pwd -P)
    [[ -f $source/member_radar.py && -f $source/more/chat_catalog.json && -f $source/vps.service ]] ||
        fail 'Запустите установку из полного архива проекта.'
    . /etc/os-release
    case "$ID:$VERSION_ID" in
        debian:12|debian:13|ubuntu:24.04) ;;
        *) fail 'Нужна Ubuntu 24.04 или Debian 12/13 с systemd.' ;;
    esac
    [[ ! -L $app && ! -L $data && ! -L $tool ]] || fail 'Неожиданная символьная ссылка в пути установки.'
    if [[ ! -f $app/.managed-v1 ]]; then
        [[ ! -e $app && ! -e $data && ! -e $tool && ! -e /etc/systemd/system/$unit ]] ||
            fail 'Каталог или служба уже заняты другой установкой.'
        if id "$account" >/dev/null 2>&1; then fail 'Пользователь tutor-radar уже существует.'; fi
    fi
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y --no-install-recommends python3 python3-venv ca-certificates nano
    install -d -m 0755 "$app" "$app/more" "$app/assets"
    touch "$app/.managed-v1"
    if ! id "$account" >/dev/null 2>&1; then
        useradd --system --user-group --no-create-home --home-dir "$data" --shell /usr/sbin/nologin "$account"
    fi
    install -d -o "$account" -g "$account" -m 0700 "$data"
    if [[ -e /etc/systemd/system/$unit ]]; then pause_service; fi
    for file in "$source"/*.py "$source"/*.json "$source"/*.js "$source"/requirements.txt; do
        install -m 0644 "$file" "$app/"
    done
    install -m 0644 "$source/more/chat_catalog.json" "$app/more/"
    install -m 0644 "$source/assets/welcome.png" "$app/assets/"
    if [[ ! -f $config ]]; then
        install -m 0640 -o root -g "$account" "$source/member.env.example" "$config"
    fi
    # The service must be able to traverse the venv, but cannot modify its code.
    ( umask 022
      python3 -m venv "$app/.venv"
      "$python" -m pip install --disable-pip-version-check --no-cache-dir -r "$app/requirements.txt"
    )
    install -m 0755 "$source/vps.sh" "$tool"
    install -m 0644 "$source/vps.service" "/etc/systemd/system/$unit"
    systemctl daemon-reload
    cd "$app"
    as_radar "$python" -B -c 'import member_radar,job_boards,edu_telegram; print("Модули загружены. Страниц заказов",len(job_boards.PAGES))'
    if (( resume )); then activate; fi
    printf '\nГотово. Рабочие данные находятся в %s. Выберите способ запуска.\n' "$data"
}

web_packages() {
    if [[ ! -f $app/.web-ready ]] || ! cmp -s "$app/requirements.txt" "$app/.web-ready"; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get update
        apt-get install -y --no-install-recommends xvfb xauth x11vnc novnc websockify fonts-dejavu-core
        [[ -r /usr/share/novnc/vnc.html ]] || fail 'Не найден клиент noVNC.'
        "$python" -m playwright install-deps chromium
        as_radar "$python" -m playwright install chromium
        cp "$app/requirements.txt" "$app/.web-ready"
    fi
}

start_service() {
    systemctl enable "$unit"
    systemctl restart "$unit"
    sleep 4
    if ! systemctl is-active --quiet "$unit"; then
        systemctl status "$unit" --no-pager -n 0 || :
        fail 'Служба не запустилась. Проверьте настройки и журнал через пункт 9.'
    fi
    printf 'Служба запущена, автозапуск включён. Можно закрыть SSH. Проверяйте сбор через пункт 4.\n'
}

# No passwords, tokens or API hashes in process arguments or command history.
set_pair() {
    local name value line staged
    staged=$(mktemp "$app/.config.XXXXXXXX")
    cp "$config" "$staged"
    while (( $# )); do
        name=$1 value=$2
        shift 2
        [[ $name =~ ^[A-Z_]+$ && $value =~ ^[a-zA-Z0-9_:-]+$ ]] || fail 'Недопустимое значение настройки.'
        while IFS= read -r line || [[ -n $line ]]; do
            if [[ $line != "$name="* ]]; then printf '%s\n' "$line"; fi
        done < "$staged" > "$staged.new"
        printf '%s=%s\n' "$name" "$value" >> "$staged.new"
        mv -f "$staged.new" "$staged"
    done
    chown "root:$account" "$staged"
    chmod 0640 "$staged"
    mv -f "$staged" "$config"
}

# Keep a previously running service available if a login is cancelled.
resume=0
resume_previous() {
    if (( resume )); then systemctl start "$unit" || :; fi
}
pause_service() {
    if systemctl is-active --quiet "$unit"; then resume=1; fi
    systemctl stop "$unit"
}
activate() { resume=0; start_service; }

menu() {
    local answer api_id api_hash recipient token
    while true; do
        printf '\nРадар репетиторов  ·  VPS\n'
        printf '%s\n' '1  Войти в ВК и MAX, включить автовступление и сбор' \
            '2  Подключить чтение Telegram' '3  Подключить выдачу в Telegram-бот' \
            '4  Состояние и статистика' '5  Локальные заявки' \
            '6  Остановить и отключить автозапуск' '7  Запустить или перезапустить с автозапуском' \
            '8  Фильтры и настройки в nano' '9  Журнал службы' '0  Выйти'
        read -r -p 'Пункт [0]  ' answer || return 0
        case "$answer" in
            1)
                web_packages
                pause_service
                as_radar timeout -k 15s 22m xvfb-run -a -s '-screen 0 1366x900x24 -nolisten tcp' "$tool" window
                activate ;;
            2)
                read -r -p 'API_ID с my.telegram.org  ' api_id
                read -rs -p 'API_HASH (скрыт)  ' api_hash
                printf '\n'
                [[ $api_id =~ ^[1-9][0-9]{0,9}$ && $api_hash =~ ^[a-fA-F0-9]{32}$ ]] || fail 'Проверьте API_ID и API_HASH.'
                pause_service
                # Only the short-lived login process sees the new settings before success.
                ( export API_ID="$api_id" API_HASH="$api_hash"
                  /usr/bin/python3 -c '
import os, sys
account, home, app, python = sys.argv[1:]
env = {"HOME":home, "USER":account, "LOGNAME":account, "PATH":"/usr/bin:/bin",
       "MEMBER_DATA":home+"/member-data", "LANG":"C.UTF-8", "TERM":"xterm-256color",
       "API_ID":os.environ["API_ID"], "API_HASH":os.environ["API_HASH"]}
os.execve("/usr/sbin/runuser", ["runuser","-u",account,"--preserve-environment","--",
          python,"-B","-u","-X","utf8",app+"/member_radar.py","--tg-login"],env)
' "$account" "$data" "$app" "$python" )
                set_pair API_ID "$api_id" API_HASH "$api_hash" TELEGRAM_ENABLED yes
                unset api_hash
                activate ;;
            3)
                read -r -p 'Числовой ID получателя в Telegram  ' recipient
                read -rs -p 'Токен бота (скрыт)  ' token
                printf '\n'
                [[ $recipient =~ ^[1-9][0-9]{0,18}$ && $token =~ ^[0-9]+:[a-zA-Z0-9_-]{20,}$ ]] || fail 'Проверьте ID и токен.'
                set_pair BOT_TOKEN "$token" LEAD_RECIPIENT_ID "$recipient"
                unset token
                printf 'Откройте бота, отправьте /start и сохраните настройки фильтра.\n'
                start_service ;;
            4) systemctl show "$unit" -p ActiveState -p SubState -p MemoryCurrent -p MemoryMax
               radar --status || :
               radar --daily || : ;;
            5) radar --leads || : ;;
            6) systemctl disable --now "$unit" ;;
            7) start_service ;;
            8) nano "$config"
               chown "root:$account" "$config"
               chmod 0640 "$config"
               printf 'Примените изменения пунктом 7.\n' ;;
            9) journalctl -u "$unit" --no-pager -n 35 ;;
            ''|0) return 0 ;;
            *) printf 'Введите номер пункта.\n' ;;
        esac
    done
}

main() {
    if [[ ${1:-} == window ]]; then screen_login; return; fi
    (( EUID == 0 )) || fail 'Запустите через sudo.'
    [[ -d /run/systemd/system ]] || fail 'Нужен VPS с работающим systemd.'
    exec 9>/run/tutor-vps.lock
    flock -n 9 || fail 'Уже открыто другое меню настройки.'
    trap resume_previous EXIT
    if [[ ${1:-} == install ]]; then install_app; fi
    [[ -x $python && -f $app/.managed-v1 ]] || fail 'Сначала запустите bash vps.sh install.'
    cd "$app"
    menu
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then main "$@"; fi
