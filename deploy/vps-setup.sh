#!/usr/bin/env bash
# Ubuntu/Debian VPS: run from the project folder (put it in /opt/tvserial-autofilter-bot).
set -e
sudo apt-get update && sudo apt-get install -y python3 python3-venv python3-dev gcc libffi-dev
python3 -m venv venv
./venv/bin/pip install -U pip && ./venv/bin/pip install -r requirements.txt
[ -f .env ] || cp .env.sample .env
echo "Edit .env, then:  sudo cp deploy/tvserial-bot.service /etc/systemd/system/ && sudo systemctl enable --now tvserial-bot"
