#!/bin/bash
# Запуск на сервере: раскладывает файлы и включает службы. Повторный запуск безопасен, база сохраняется.
set -e
SRC_DIR="${PANEL_SRC_DIR:-/root/panel-src}"
if [ ! -f "$SRC_DIR/web.py" ]; then
  echo "Panel source not found at $SRC_DIR" >&2
  exit 1
fi
id panel >/dev/null 2>&1 || useradd --system --home /var/lib/panel --shell /usr/sbin/nologin panel
install -d -o panel -g panel -m 700 /var/lib/panel; install -d -m 755 /opt/panel
cp "$SRC_DIR"/{db.py,collector.py,wb.py,web.py,app.html,login.html,admin.py} /opt/panel/; chmod 644 /opt/panel/*.*
L='collector web'; [ -f /etc/panel/wb-keys.env ] && L="$L wb"     # без ключа WB работает только Ozon
for s in $L; do
case $s in collector) K='EnvironmentFile=/etc/panel/ozon-keys.env';; wb) K='EnvironmentFile=/etc/panel/wb-keys.env';; *) K='';; esac
cat > /etc/systemd/system/panel-$s.service <<U
[Unit]
After=network-online.target
Wants=network-online.target
[Service]
User=panel
WorkingDirectory=/opt/panel
$K
ExecStart=/usr/bin/python3 -B /opt/panel/$s.py
Restart=always
RestartSec=5
ProtectSystem=strict
ReadWritePaths=/var/lib/panel
ProtectHome=true
PrivateTmp=true
NoNewPrivileges=true
[Install]
WantedBy=multi-user.target
U
done
systemctl daemon-reload; for s in $L; do systemctl enable panel-$s; systemctl restart panel-$s; done
