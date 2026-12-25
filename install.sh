#!/bin/sh
# Install without a .deb (any distro):   sudo ./install.sh
# Remove:                                sudo ./install.sh --uninstall
set -e
PREFIX=/opt/tslinux
BIN=/usr/local/bin
if [ "$(id -u)" -ne 0 ]; then echo "Chạy với sudo: sudo ./install.sh"; exit 1; fi

if [ "$1" = "--uninstall" ]; then
  systemctl disable --now tslinux.service 2>/dev/null || true
  rm -f /etc/systemd/system/tslinux.service $BIN/tslinux $BIN/tslinux-gui \
        /usr/share/applications/tslinux.desktop /etc/modules-load.d/tslinux-msr.conf \
        /usr/share/polkit-1/actions/org.tslinux.policy /usr/share/icons/hicolor/256x256/apps/tslinux.png
  rm -rf "$PREFIX"
  systemctl daemon-reload 2>/dev/null || true
  echo "Đã gỡ. Cấu hình vẫn giữ tại /etc/tslinux (xóa tay nếu muốn)."
  exit 0
fi

python3 -c "import flet" 2>/dev/null || python3 -c "import tkinter" 2>/dev/null || {
  echo "Cần Flet (giao diện Material 3: sudo pip install flet==0.28.3) hoặc Tkinter (giao diện dự phòng)."
  echo "Tkinter: Ubuntu/Debian: sudo apt install python3-tk"
  echo "               Fedora: sudo dnf install python3-tkinter   Arch: sudo pacman -S tk"
  exit 1; }

cd "$(dirname "$0")"
mkdir -p "$PREFIX/ui" /usr/share/icons/hicolor/256x256/apps /etc/tslinux /var/lib/tslinux /var/log/tslinux /usr/share/polkit-1/actions
install -m 755 tslinux.py                  "$PREFIX/tslinux.py"
install -m 644 ui/main.py                  "$PREFIX/ui/main.py"
install -m 644 packaging/tslinux.png       /usr/share/icons/hicolor/256x256/apps/tslinux.png
install -m 755 packaging/tslinux-root-gui  "$PREFIX/tslinux-root-gui"
install -m 755 packaging/tslinux           "$BIN/tslinux"
install -m 755 packaging/tslinux-gui       "$BIN/tslinux-gui"
install -m 644 packaging/org.tslinux.policy /usr/share/polkit-1/actions/org.tslinux.policy
sed "s#/usr/bin/tslinux-gui#$BIN/tslinux-gui#" packaging/tslinux.desktop > /usr/share/applications/tslinux.desktop
install -m 644 tslinux.service /etc/systemd/system/tslinux.service
echo msr > /etc/modules-load.d/tslinux-msr.conf
modprobe msr || true
systemctl daemon-reload 2>/dev/null || true

echo "Đã cài. Mở GUI: tslinux-gui  |  Trạng thái: sudo tslinux status"
echo "Chạy nền khi boot: bật 'Áp dụng khi boot' trong Options rồi: sudo systemctl enable --now tslinux"
