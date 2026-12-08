#!/bin/sh
# Build the Debian/Ubuntu package:  ./build-deb.sh   ->  dist/tslinux_<version>_all.deb
# Needs only dpkg-deb (package "dpkg", present on every Debian/Ubuntu system).
set -e
cd "$(dirname "$0")"
VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' tslinux.py)
[ -n "$VERSION" ] || { echo "Không đọc được VERSION trong tslinux.py"; exit 1; }
PKG=build/tslinux_${VERSION}_all
rm -rf "$PKG"
mkdir -p "$PKG/DEBIAN" "$PKG/opt/tslinux" "$PKG/usr/bin" "$PKG/usr/share/applications" \
         "$PKG/usr/share/polkit-1/actions" "$PKG/lib/systemd/system" "$PKG/usr/lib/modules-load.d" \
         "$PKG/usr/share/doc/tslinux" dist

install -m 755 tslinux.py                  "$PKG/opt/tslinux/tslinux.py"
install -m 755 packaging/tslinux-root-gui  "$PKG/opt/tslinux/tslinux-root-gui"
install -m 755 packaging/tslinux           "$PKG/usr/bin/tslinux"
install -m 755 packaging/tslinux-gui       "$PKG/usr/bin/tslinux-gui"
install -m 644 packaging/tslinux.desktop   "$PKG/usr/share/applications/tslinux.desktop"
install -m 644 packaging/org.tslinux.policy "$PKG/usr/share/polkit-1/actions/org.tslinux.policy"
install -m 644 tslinux.service             "$PKG/lib/systemd/system/tslinux.service"
install -m 644 README.md                   "$PKG/usr/share/doc/tslinux/README.md"
echo msr > "$PKG/usr/lib/modules-load.d/tslinux-msr.conf"

sed "s/@VERSION@/$VERSION/" packaging/debian/control.in > "$PKG/DEBIAN/control"
for f in postinst prerm postrm; do install -m 755 "packaging/debian/$f" "$PKG/DEBIAN/$f"; done

dpkg-deb --root-owner-group --build "$PKG" "dist/tslinux_${VERSION}_all.deb"
echo "OK: dist/tslinux_${VERSION}_all.deb"
