#!/bin/sh
# Build the Debian/Ubuntu package.
#   ./build-deb.sh                        -> dist/tslinux_<ver>_all.deb   (Tk UI, or Material UI if Flet is pip-installed)
#   BUNDLE=ui/build/linux ./build-deb.sh  -> dist/tslinux_<ver>_amd64.deb (bundled Material 3 app from `flet build linux`)
# Needs only dpkg-deb.
set -e
cd "$(dirname "$0")"
VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' tslinux.py)
[ -n "$VERSION" ] || { echo "Không đọc được VERSION trong tslinux.py"; exit 1; }
BUNDLE=${BUNDLE:-}
if [ -n "$BUNDLE" ]; then
  [ -x "$BUNDLE/tslinux" ] || { echo "BUNDLE=$BUNDLE không chứa file chạy 'tslinux'"; exit 1; }
  ARCH=amd64
  DEPENDS="python3 (>= 3.8), pkexec | policykit-1, kmod, libgtk-3-0 | libgtk-3-0t64, liblzma5"
  RECOMMENDS=", gstreamer1.0-plugins-base, python3-tk"
else
  ARCH=all
  DEPENDS="python3 (>= 3.8), python3-tk, pkexec | policykit-1, kmod"
  RECOMMENDS=""
fi
PKG=build/tslinux_${VERSION}_${ARCH}
rm -rf "$PKG"
mkdir -p "$PKG/DEBIAN" "$PKG/opt/tslinux/ui" "$PKG/usr/bin" "$PKG/usr/share/applications" \
         "$PKG/usr/share/polkit-1/actions" "$PKG/lib/systemd/system" "$PKG/usr/lib/modules-load.d" \
         "$PKG/usr/share/doc/tslinux" "$PKG/usr/share/icons/hicolor/256x256/apps" dist

install -m 755 tslinux.py                  "$PKG/opt/tslinux/tslinux.py"
install -m 644 ui/main.py                  "$PKG/opt/tslinux/ui/main.py"
install -m 755 packaging/tslinux-root-gui  "$PKG/opt/tslinux/tslinux-root-gui"
install -m 755 packaging/tslinux           "$PKG/usr/bin/tslinux"
install -m 755 packaging/tslinux-gui       "$PKG/usr/bin/tslinux-gui"
install -m 644 packaging/tslinux.desktop   "$PKG/usr/share/applications/tslinux.desktop"
install -m 644 packaging/tslinux.png       "$PKG/usr/share/icons/hicolor/256x256/apps/tslinux.png"
install -m 644 packaging/org.tslinux.policy "$PKG/usr/share/polkit-1/actions/org.tslinux.policy"
install -m 644 tslinux.service             "$PKG/lib/systemd/system/tslinux.service"
install -m 644 README.md                   "$PKG/usr/share/doc/tslinux/README.md"
echo msr > "$PKG/usr/lib/modules-load.d/tslinux-msr.conf"
if [ -n "$BUNDLE" ]; then
  mkdir -p "$PKG/opt/tslinux/app"
  cp -a "$BUNDLE"/. "$PKG/opt/tslinux/app/"
fi

sed -e "s/@VERSION@/$VERSION/" -e "s/@ARCH@/$ARCH/" -e "s/@DEPENDS@/$DEPENDS/" -e "s/@RECOMMENDS@/$RECOMMENDS/" \
    packaging/debian/control.in > "$PKG/DEBIAN/control"
for f in postinst prerm postrm; do install -m 755 "packaging/debian/$f" "$PKG/DEBIAN/$f"; done

dpkg-deb --root-owner-group --build "$PKG" "dist/tslinux_${VERSION}_${ARCH}.deb"
echo "OK: dist/tslinux_${VERSION}_${ARCH}.deb"
