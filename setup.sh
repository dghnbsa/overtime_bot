#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

python3 -m venv venv
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt

if [ ! -f .env ]; then
    cp .env.example .env
    chmod 600 .env
    echo "Da tao .env tu .env.example - hay dien token vao $DIR/.env roi chay lai: systemctl restart overtime_bot overtime_zalo_bot"
fi

sed "s|/root/overtime_bot|$DIR|g" deploy/overtime_bot.service > /etc/systemd/system/overtime_bot.service
sed "s|/root/overtime_bot|$DIR|g" deploy/overtime_zalo_bot.service > /etc/systemd/system/overtime_zalo_bot.service

systemctl daemon-reload
systemctl enable --now overtime_bot.service overtime_zalo_bot.service
systemctl is-active overtime_bot.service overtime_zalo_bot.service || true
