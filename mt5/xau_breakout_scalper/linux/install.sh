#!/bin/bash
# XauBot installer for a small Linux cloud server: Ubuntu 24.04 on x86 (AMD/Intel), e.g. Oracle Cloud
# "Always Free" VM.Standard.E2.1.Micro or Google Cloud e2-micro.
#
# Puts MetaTrader 5 (under Wine, MetaQuotes' supported way to run MT5 on Linux), the XauBreakoutScalper
# EA and the XauBot phone panel on the server, and makes the panel reachable from your phone, privately,
# through Tailscale. Step-by-step guide: FREE_SETUP.md (same folder).
#
# Usage, as root (the cloud runs it for you if you paste the snippet from FREE_SETUP.md as the server's
# cloud-init / startup script; Google runs startup scripts at every boot, which is fine):
#     TS_AUTHKEY='tskey-auth-...' PANEL_PASSWORD='four random words' bash install.sh
# It saves the settings, then continues as the systemd service "xaubot-install", which retries after
# errors and resumes after a reboot. Finished steps are skipped when it runs again.
# Progress: https://<server's Tailscale name>/ (on your phone) or /var/log/xaubot-install.log.
set -Eeuo pipefail

REPO="${XAUBOT_REPO:-Joshuan23/Jarvis}"
BRANCH="${XAUBOT_BRANCH:-claude/upbeat-albattani-dycyfa}"
PORT=8710
BOT_USER=xaubot
BOT_HOME=/home/$BOT_USER
PREFIX=$BOT_HOME/.mt5                       # Wine folder ("C:" drive is $PREFIX/drive_c)
TERM_DIR=$PREFIX/drive_c/MT5Bot              # portable MT5, C:\MT5Bot as on the Windows install
APP=/opt/xaubot/app                         # this repository's mt5/xau_breakout_scalper folder
VENV=/opt/xaubot/venv
CONF=/etc/xaubot/install.env                # settings for the installer (root only)
PANEL_ENV=/etc/xaubot/panel.env             # settings for the panel service (root only)
STATE=/var/lib/xaubot-install
LOG=/var/log/xaubot-install.log
MT5_URL="https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe"
SELF=/usr/local/sbin/xaubot-install

die() {
    echo "ERROR: $*" >&2
    if [ "${PHASE:-1}" = 2 ]; then echo "$*" > "$STATE/error"; fi
    exit 1
}
[ "$(id -u)" = 0 ] || die "run as root (sudo bash install.sh)"

# ------------------------------------------------------------------------------------------ phase 1
# Validate and save the settings, then hand over to a systemd service (cloud-init returns quickly).
if [ "${1:-}" != "--run" ]; then
    if [ -f "$STATE/done-panel" ]; then          # a startup script that runs at every boot: nothing to do
        echo "XauBot is already installed."; exit 0
    fi
    [ "$(uname -m)" = x86_64 ] || die "this server is $(uname -m). MT5 needs an x86 (AMD/Intel) server: \
on Oracle choose VM.Standard.E2.1.Micro (not Ampere), on Google e2-micro."
    TS_AUTHKEY="${TS_AUTHKEY:-}"
    PANEL_PASSWORD="${PANEL_PASSWORD:-}"
    if [ -f "$CONF" ] && [ -z "$PANEL_PASSWORD" ]; then      # running again: keep the saved settings
        echo "Using the saved settings in $CONF"
    else
        [ ${#PANEL_PASSWORD} -ge 12 ] || die "PANEL_PASSWORD must have at least 12 characters"
        case "$PANEL_PASSWORD" in *[\'\"\\\$\`]*) die "PANEL_PASSWORD: use letters, digits and spaces only" ;; esac
        [[ "$PANEL_PASSWORD" != *$'\n'* ]] || die "PANEL_PASSWORD must be one line"
        [[ "$TS_AUTHKEY" == tskey-* ]] || die "TS_AUTHKEY must be a Tailscale auth key (starts with tskey-)"
        [[ "$TS_AUTHKEY" =~ ^[A-Za-z0-9_-]+$ ]] || die "TS_AUTHKEY contains unexpected characters"
        install -d -m 700 /etc/xaubot
        umask 077
        printf "PANEL_PASSWORD='%s'\nTS_AUTHKEY='%s'\nREPO='%s'\nBRANCH='%s'\n" \
            "$PANEL_PASSWORD" "$TS_AUTHKEY" "$REPO" "$BRANCH" > "$CONF"
    fi
    install -m 700 "$0" "$SELF"
    cat > /etc/systemd/system/xaubot-install.service <<EOF
[Unit]
Description=XauBot installer (retries until finished)
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
ExecStart=$SELF --run
Restart=on-failure
RestartSec=120
TimeoutStartSec=infinity

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable xaubot-install.service >/dev/null 2>&1
    systemctl restart --no-block xaubot-install.service
    echo "Installing in the background. Follow it with:  tail -f $LOG"
    exit 0
fi

# ------------------------------------------------------------------------------------------ phase 2
PHASE=2
exec >>"$LOG" 2>&1
chmod 644 "$LOG"                            # shown on the progress page: never log secrets
# shellcheck disable=SC1090
. "$CONF"
mkdir -p "$STATE"
rm -f "$STATE/error"
trap 'echo "$CURRENT failed (line $LINENO)" > "$STATE/error"; echo "!! $CURRENT failed at line $LINENO"' ERR
CURRENT="Starting"

step() {   # step <id> <text>: returns 1 (skip) if it already finished
    CURRENT="$2"
    if [ -f "$STATE/done-$1" ]; then return 1; fi
    echo "$2" > "$STATE/step"
    echo; echo "== $(date -u '+%F %T') UTC  $2"
    return 0
}
done_step() { touch "$STATE/done-$1"; }

as_bot() {   # run a command as the bot user with a clean Wine environment (TMPDIR & co. upset Wine)
    runuser -u "$BOT_USER" -- env -i HOME="$BOT_HOME" USER="$BOT_USER" LOGNAME="$BOT_USER" \
        PATH=/opt/wine-staging/bin:/usr/local/bin:/usr/bin:/bin DISPLAY=:99 WINEPREFIX="$PREFIX" WINEDEBUG=-all \
        WINEDLLOVERRIDES="mscoree,mshtml=" "$@"
}

wine_retry() {   # Wine has aborted at start-up now and then; try a few times
    local n
    for n in 1 2 3; do
        if as_bot "$@"; then return 0; fi
        echo "   (attempt $n failed, retrying)"; sleep 5
    done
    return 1
}

apt_get() { apt-get -o DPkg::Lock::Timeout=900 "$@"; }   # a fresh server is often busy with updates

echo; echo "######## XauBot install run $(date -u '+%F %T') UTC, branch $BRANCH"
export DEBIAN_FRONTEND=noninteractive

if step swap "Step 1 of 10: memory (swap file)"; then
    if ! swapon --show | grep -q /swapfile; then
        fallocate -l 4G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=4096
        chmod 600 /swapfile
        mkswap /swapfile
        swapon /swapfile
        grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    fi
    done_step swap
fi

if step base "Step 2 of 10: system packages"; then
    apt_get update -q
    apt_get install -y -q curl ca-certificates gnupg xvfb python3-venv python3-pip iptables cabextract
    done_step base
fi

if step app "Step 3 of 10: download XauBot ($BRANCH)"; then
    tmp=$(mktemp -d)
    curl -fsSL --retry 5 "https://codeload.github.com/$REPO/tar.gz/refs/heads/$BRANCH" -o "$tmp/app.tgz"
    tar -xzf "$tmp/app.tgz" -C "$tmp"
    src=$(find "$tmp" -maxdepth 3 -type d -path '*/mt5/xau_breakout_scalper' | head -1)
    [ -n "$src" ] || die "mt5/xau_breakout_scalper not found in $REPO@$BRANCH"
    rm -rf "$APP.new" && mkdir -p /opt/xaubot && cp -a "$src" "$APP.new"
    rm -rf "$APP" && mv "$APP.new" "$APP"
    rm -rf "$tmp"
    done_step app
fi

if step tailscale "Step 4 of 10: Tailscale (private link to your phone)"; then
    command -v tailscale >/dev/null || curl -fsSL https://tailscale.com/install.sh | sh
    systemctl enable --now tailscaled
    if ! tailscale status >/dev/null 2>&1; then
        [ -n "${TS_AUTHKEY:-}" ] || die "Tailscale is not signed in and no TS_AUTHKEY is saved"
        tailscale up --auth-key="$TS_AUTHKEY" --hostname=xaubot
    fi
    sed -i '/^TS_AUTHKEY=/d' "$CONF"              # the key is used up; don't keep it
    # accept the Tailscale network on Oracle's firewall (it rejects everything but SSH by default)
    cat > /etc/systemd/system/xaubot-firewall.service <<'EOF'
[Unit]
Description=XauBot firewall rules
After=network-pre.target tailscaled.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'iptables -C INPUT -i tailscale0 -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -i tailscale0 -j ACCEPT'
ExecStart=/bin/sh -c 'iptables -C OUTPUT -d 169.254.169.254 -p tcp --dport 80 -m owner --uid-owner xaubot -j REJECT 2>/dev/null || iptables -I OUTPUT 1 -d 169.254.169.254 -p tcp --dport 80 -m owner --uid-owner xaubot -j REJECT || true'

[Install]
WantedBy=multi-user.target
EOF
    id "$BOT_USER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$BOT_USER"
    systemctl daemon-reload
    systemctl enable --now xaubot-firewall.service
    done_step tailscale
fi
id "$BOT_USER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$BOT_USER"

# show the progress page on the panel's address until the panel takes over
if [ ! -f "$STATE/done-panel" ] && ! systemctl is-active --quiet xaubot-progress; then
    systemctl reset-failed xaubot-progress >/dev/null 2>&1 || true
    systemd-run --unit=xaubot-progress --property=DynamicUser=yes --property=Restart=on-failure \
        /usr/bin/python3 "$APP/linux/progress.py" "$PORT" || true
fi
if step serve "Step 5 of 10: publish the address on Tailscale (HTTPS)"; then
    ok=""
    for _ in $(seq 1 30); do
        if timeout 30 tailscale serve --bg "$PORT"; then ok=1; break; fi
        echo "   Tailscale serve failed. Turn on HTTPS: Tailscale admin console -> DNS -> Enable HTTPS. Retrying in 1 min."
        echo "Waiting for you to turn on HTTPS in Tailscale (admin console -> DNS)" > "$STATE/step"
        sleep 60
    done
    [ -n "$ok" ] || die "could not publish the panel with 'tailscale serve' (is HTTPS enabled in Tailscale?)"
    tailscale serve status || true
    done_step serve
fi

if step wine "Step 6 of 10: Wine (runs MetaTrader 5 on Linux; the longest step)"; then
    # Same source as MetaQuotes' official mt5linux.sh: WineHQ packages. Ubuntu's own Wine as a fallback.
    . /etc/os-release
    if dpkg --add-architecture i386 && install -d -m 755 /etc/apt/keyrings &&
       curl -fsSL --retry 5 https://dl.winehq.org/wine-builds/winehq.key | gpg --batch --yes --dearmor -o /etc/apt/keyrings/winehq-archive.key &&
       curl -fsSL --retry 5 -o "/etc/apt/sources.list.d/winehq-$VERSION_CODENAME.sources" \
            "https://dl.winehq.org/wine-builds/ubuntu/dists/$VERSION_CODENAME/winehq-$VERSION_CODENAME.sources" &&
       apt_get update -q && apt_get install -y -q --install-recommends winehq-staging; then
        echo "   WineHQ staging installed"
    else
        echo "   WineHQ packages failed; using Ubuntu's Wine"
        rm -f /etc/apt/sources.list.d/winehq-*.sources
        apt_get update -q
        apt_get install -y -q wine64 wine winbind
    fi
    wine --version
    done_step wine
fi

if step display "Step 7 of 10: virtual screen for MT5"; then
    cat > /etc/systemd/system/xaubot-xvfb.service <<EOF
[Unit]
Description=Virtual screen :99 for MetaTrader 5
After=network.target

[Service]
User=$BOT_USER
ExecStart=/usr/bin/Xvfb :99 -screen 0 1280x800x24 -nolisten tcp
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable --now xaubot-xvfb.service
    sleep 2
    done_step display
fi
systemctl start xaubot-xvfb.service

if step mt5 "Step 8 of 10: MetaTrader 5 (download and install)"; then
    if [ ! -f "$PREFIX/system.reg" ]; then
        wine_retry wineboot -u
        as_bot wineserver -w || true
    fi
    wine_retry wine reg add 'HKCU\Software\Wine' /v Version /d win10 /f
    if [ ! -f "$TERM_DIR/terminal64.exe" ]; then
        curl -fsSL --retry 5 "$MT5_URL" -o "$BOT_HOME/mt5setup.exe"
        chown "$BOT_USER:" "$BOT_HOME/mt5setup.exe"
        # /auto = silent install. The web installer downloads the terminal, then usually opens it.
        (trap - ERR; as_bot timeout 1800 wine "$BOT_HOME/mt5setup.exe" /auto || true) &
        setup_pid=$!
        inst=""
        for _ in $(seq 1 360); do
            exe=$(find "$PREFIX/drive_c" -maxdepth 3 -iname terminal64.exe -path '*Program Files*' 2>/dev/null | head -1)
            if [ -n "$exe" ] && [ -f "$(dirname "$exe")/metaeditor64.exe" ]; then inst=$(dirname "$exe"); break; fi
            sleep 5
        done
        [ -n "$inst" ] || die "MT5 did not install (no terminal64.exe after 30 min)"
        echo "   installed in $inst"
        sleep 60                                   # let the installer finish writing files
        as_bot wineserver -k || true               # closes the installer and the terminal it opened
        wait "$setup_pid" 2>/dev/null || true
        sleep 3
        rm -rf "$TERM_DIR.new" && cp -a "$inst" "$TERM_DIR.new" && mv "$TERM_DIR.new" "$TERM_DIR"
        chown -R "$BOT_USER:" "$TERM_DIR"
        rm -f "$BOT_HOME/mt5setup.exe"
    fi
    done_step mt5
fi

if step ea "Step 9 of 10: install and compile the bot (EA)"; then
    if [ ! -f "$TERM_DIR/MQL5/Include/Trade/Trade.mqh" ]; then   # first start unpacks the MQL5 folder
        (trap - ERR; as_bot wine 'C:\MT5Bot\terminal64.exe' /portable || true) &
        for _ in $(seq 1 120); do [ -f "$TERM_DIR/MQL5/Include/Trade/Trade.mqh" ] && break; sleep 5; done
        sleep 20
        as_bot wine taskkill /IM terminal64.exe || true
        sleep 15
        as_bot wineserver -k || true
    fi
    runuser -u "$BOT_USER" -- mkdir -p "$TERM_DIR/MQL5/Experts" "$TERM_DIR/MQL5/Presets" "$TERM_DIR/MQL5/Scripts"
    install -o "$BOT_USER" -m 644 "$APP/Experts/XauBreakoutScalper.mq5" "$TERM_DIR/MQL5/Experts/"
    install -o "$BOT_USER" -m 644 "$APP/Scripts/MakeSpreadStressSymbol.mq5" "$TERM_DIR/MQL5/Scripts/"
    install -o "$BOT_USER" -m 644 "$APP"/Presets/*.set "$TERM_DIR/MQL5/Presets/"
    rm -f "$TERM_DIR/MQL5/Experts/XauBreakoutScalper.ex5" "$TERM_DIR/compile.log"
    as_bot wine 'C:\MT5Bot\metaeditor64.exe' /portable \
        '/compile:C:\MT5Bot\MQL5\Experts\XauBreakoutScalper.mq5' '/inc:C:\MT5Bot\MQL5' '/log:C:\MT5Bot\compile.log' || true
    as_bot wineserver -w || true
    if [ -f "$TERM_DIR/compile.log" ]; then
        iconv -f UTF-16LE -t UTF-8 "$TERM_DIR/compile.log" 2>/dev/null | tr -d '\r' | tail -5 || tail -c 2000 "$TERM_DIR/compile.log"
    fi
    [ -f "$TERM_DIR/MQL5/Experts/XauBreakoutScalper.ex5" ] || die "the EA did not compile (see the compile log above)"
    done_step ea
fi

if step panel "Step 10 of 10: the XauBot panel"; then
    [ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"
    "$VENV/bin/pip" install -q --upgrade pip
    "$VENV/bin/pip" install -q -r "$APP/panel/requirements.txt"
    install -d -o "$BOT_USER" -m 700 "$BOT_HOME/data" "$BOT_HOME/.config" "$BOT_HOME/.config/xaubot"
    umask 077
    cat > "$PANEL_ENV" <<EOF
PANEL_BACKEND=terminal
PANEL_PASSWORD="$PANEL_PASSWORD"
PANEL_HOST=127.0.0.1
PANEL_PORT=$PORT
PANEL_DATA_DIR=$BOT_HOME/data
PANEL_KEY_FILE=$BOT_HOME/.config/xaubot/credentials.key
MT5_TERMINAL_DIR=$TERM_DIR
WINEPREFIX=$PREFIX
DISPLAY=:99
EOF
    umask 022
    cat > /etc/systemd/system/xaubot-panel.service <<EOF
[Unit]
Description=XauBot phone panel (starts and watches MetaTrader 5)
After=network-online.target xaubot-xvfb.service
Wants=network-online.target xaubot-xvfb.service

[Service]
User=$BOT_USER
WorkingDirectory=$APP
EnvironmentFile=$PANEL_ENV
Environment=PATH=/opt/wine-staging/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=$VENV/bin/python panel/app.py
Restart=always
RestartSec=5
# keep MT5 running while the panel restarts (the panel finds it again)
KillMode=process

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl stop xaubot-progress 2>/dev/null || true
    systemctl enable --now xaubot-panel.service
    for _ in $(seq 1 30); do
        curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break
        sleep 2
    done
    curl -fsS "http://127.0.0.1:$PORT/healthz" || die "the panel did not start (journalctl -u xaubot-panel)"
    done_step panel
fi

echo "Finished" > "$STATE/step"
rm -f "$STATE/error"
echo; echo "== $(date -u '+%F %T') UTC  Finished. Open https://$(tailscale status --json 2>/dev/null |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null || echo 'xaubot.<your-tailnet>.ts.net')/ on your phone."
systemctl disable xaubot-install.service >/dev/null 2>&1 || true
