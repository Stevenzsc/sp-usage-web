#!/usr/bin/env bash
# Install or update sp-usage-web as a background service on Debian/Ubuntu.
#   sudo bash deploy/install.sh            # local only (127.0.0.1:8765)
#   sudo bash deploy/install.sh --public   # also HTTPS on the internet via Caddy
# Re-run after `git pull` to update.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "请用 sudo 运行：sudo bash deploy/install.sh"; exit 1; }

SRC="$(cd "$(dirname "$0")/.." && pwd)"
DIR=/opt/sp-usage-web
ENV_FILE=/etc/sp-usage-web.env
PUBLIC=0; [ "${1:-}" = "--public" ] && PUBLIC=1

apt-get update -qq
apt-get install -y -qq python3 curl >/dev/null
id spweb >/dev/null 2>&1 || useradd --system --home-dir "$DIR" --shell /usr/sbin/nologin spweb
mkdir -p "$DIR/data"
rm -rf "$DIR/static"
cp -r "$SRC/app.py" "$SRC/sp_client.py" "$SRC/static" "$DIR/"
chown -R spweb:spweb "$DIR/data"
chmod 700 "$DIR/data"

if [ ! -s "$ENV_FILE" ] && [ -n "${SP_WEB_PASSWORD:-}" ]; then
  # Non-interactive (e.g. a Google Cloud startup script)
  [[ "$SP_WEB_PASSWORD" =~ ^[A-Za-z0-9._@#%+=!-]{8,}$ ]] || { echo "SP_WEB_PASSWORD 至少 8 位，只能用字母数字和 ._@#%+=!-"; exit 1; }
  (umask 077; printf 'SP_WEB_PASSWORD=%s\n' "$SP_WEB_PASSWORD" > "$ENV_FILE")
fi
if [ ! -s "$ENV_FILE" ]; then
  [ -r /dev/tty ] || { echo "没有终端可输入密码：请用 SP_WEB_PASSWORD=... 运行"; exit 1; }
  while :; do
    read -rsp "给网页设一个访问密码（至少 8 位，只用字母数字和 ._@#%+=!-）: " P1 </dev/tty; echo
    read -rsp "再输一次: " P2 </dev/tty; echo
    if [ "$P1" = "$P2" ] && [[ "$P1" =~ ^[A-Za-z0-9._@#%+=!-]{8,}$ ]]; then break; fi
    echo "两次不一致、太短或有不支持的字符，再来一次。"
  done
  (umask 077; printf 'SP_WEB_PASSWORD=%s\n' "$P1" > "$ENV_FILE")
  unset P1 P2
fi

cat > /etc/systemd/system/sp-usage-web.service <<EOF
[Unit]
Description=SP usage web
After=network-online.target
Wants=network-online.target

[Service]
User=spweb
WorkingDirectory=$DIR
EnvironmentFile=$ENV_FILE
ExecStart=/usr/bin/python3 $DIR/app.py --host 127.0.0.1 --port 8765 --no-browser
Restart=on-failure
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DIR/data

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now sp-usage-web >/dev/null
systemctl restart sp-usage-web

if [ "$PUBLIC" = 1 ]; then
  IP="$(curl -fs -H 'Metadata-Flavor: Google' \
    http://metadata.google.internal/computeMetadata/v1/instance/network-interfaces/0/access-configs/0/external-ip || true)"
  HOST="${DOMAIN:-}"
  if [ -z "$HOST" ]; then
    [ -n "$IP" ] || { echo "拿不到外网 IP，请用 DOMAIN=你的域名 sudo -E bash deploy/install.sh --public"; exit 1; }
    HOST="${IP//./-}.sslip.io"
  fi
  apt-get install -y -qq caddy >/dev/null
  logger -t sp-usage-web "https://$HOST" 2>/dev/null || true
  mkdir -p /etc/caddy
  [ -f /etc/caddy/Caddyfile ] && cp /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.bak-$(date +%Y%m%d%H%M%S)"
  printf '%s {\n\treverse_proxy 127.0.0.1:8765\n}\n' "$HOST" > /etc/caddy/Caddyfile
  systemctl enable caddy >/dev/null
  systemctl restart caddy
  echo
  echo "装好了。用手机打开： https://$HOST"
  echo "第一次打开要等一两分钟让 Caddy 申请 HTTPS 证书；需要防火墙放行 80 和 443 端口。"
else
  echo
  echo "装好了，服务只在本机 127.0.0.1:8765。要从手机访问，见 README 的 Tailscale 或 --public 说明。"
fi
