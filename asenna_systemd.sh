#!/usr/bin/env bash
set -euo pipefail

PALVELU_NIMI="viestiseina"
KANSIO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KAYTTAJA="${SUDO_USER:-$USER}"
PORTTI="${PORTTI:-5000}"
ADMIN_KAYTTAJA="${ADMIN_KAYTTAJA:-admin}"

if [ "$(id -u)" -ne 0 ]; then
  echo "Suorita tämä skripti sudolla: sudo ./asenna_systemd.sh"
  exit 1
fi

if [ -z "${ADMIN_SALASANA:-}" ]; then
  read -rsp "Anna ADMIN_SALASANA (jätä tyhjäksi jos ei käytössä): " ADMIN_SALASANA
  echo ""
fi

if ! python3 -m venv --help >/dev/null 2>&1; then
  echo "Asennetaan python3-venv..."
  apt-get update -qq
  apt-get install -y -qq python3-venv python3-pip
fi

if [ -d "$KANSIO/venv" ] && [ ! -x "$KANSIO/venv/bin/pip" ]; then
  rm -rf "$KANSIO/venv"
fi

if [ ! -d "$KANSIO/venv" ]; then
  python3 -m venv "$KANSIO/venv"
fi

"$KANSIO/venv/bin/pip" install --upgrade pip >/dev/null
"$KANSIO/venv/bin/pip" install flask gunicorn >/dev/null

chown -R "$KAYTTAJA:$KAYTTAJA" "$KANSIO"

SALAINEN_AVAIN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
SERVICE_POLKU="/etc/systemd/system/${PALVELU_NIMI}.service"

cat > "$SERVICE_POLKU" <<EOF
[Unit]
Description=Viestiseina Flask-sovellus
After=network.target

[Service]
User=$KAYTTAJA
Group=$KAYTTAJA
WorkingDirectory=$KANSIO
Environment="FLASK_SECRET_KEY=$SALAINEN_AVAIN"
Environment="ADMIN_KAYTTAJA=$ADMIN_KAYTTAJA"
Environment="ADMIN_SALASANA=$ADMIN_SALASANA"
ExecStart=$KANSIO/venv/bin/gunicorn --workers 2 --bind 0.0.0.0:$PORTTI app:app
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "$PALVELU_NIMI"
systemctl restart "$PALVELU_NIMI"

echo "Valmis. Palvelu '$PALVELU_NIMI' on käynnistetty porttiin $PORTTI."
systemctl status "$PALVELU_NIMI" --no-pager
