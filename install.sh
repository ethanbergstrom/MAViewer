#!/bin/sh
# Run from the folder holding ma_viewer.py:  sudo sh install.sh
set -e
apt-get update
apt-get install -y python3-pygame fonts-dejavu-core \
    libegl1 libegl-mesa0 libgles2 libgbm1 libgl1-mesa-dri \
    libgl1 libglx-mesa0

install -D -m 755 ma_viewer.py /opt/ma-viewer/ma_viewer.py

if [ ! -f /etc/ma-viewer.env ]; then
cat > /etc/ma-viewer.env <<'EOF'
MA_URL=http://192.168.1.10:8095
MA_TOKEN=paste-your-long-lived-token
# Player name as shown in Music Assistant. Empty = whatever is playing.
MA_PLAYER=
EOF
chmod 600 /etc/ma-viewer.env
fi

cat > /etc/systemd/system/ma-viewer.service <<'EOF'
[Unit]
Description=Music Assistant now-playing screen
After=network-online.target
Wants=network-online.target
Conflicts=getty@tty1.service
After=getty@tty1.service

[Service]
EnvironmentFile=/etc/ma-viewer.env
Environment=SDL_VIDEODRIVER=kmsdrm PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 /opt/ma-viewer/ma_viewer.py
TTYPath=/dev/tty1
StandardInput=tty
StandardOutput=journal
StandardError=journal
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable ma-viewer
echo "Now edit /etc/ma-viewer.env, then: sudo systemctl restart ma-viewer"