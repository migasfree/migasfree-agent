#!/bin/bash
set -e
umask 022

PROJECT_ROOT=$(pwd)
RAW_VERSION=${1:-$(grep -m 1 "^version[[:space:]]*=[[:space:]]*" pyproject.toml | sed 's/version[[:space:]]*=[[:space:]]*"\(.*\)"/\1/')}
VERSION="${RAW_VERSION#v}"
if [ -z "$VERSION" ]; then
    echo "ERROR: Could not determine package version." >&2
    exit 1
fi

DEB_DIR="packaging/deb"
RPM_DIR="packaging/rpm"
DIST_DIR="dist"

TMP_ROOT=$(mktemp -d)
trap 'rm -rf "$TMP_ROOT"' EXIT

LAUNCHER_SCRIPT="$TMP_ROOT/migasfree-agent"
cat <<'EOF' > "$LAUNCHER_SCRIPT"
#!/usr/bin/python3
import sys

sys.path.insert(0, '/usr/share/migasfree-agent')
from migasfree_agent.agent import main

if __name__ == '__main__':
    main()
EOF
chmod 755 "$LAUNCHER_SCRIPT"

echo "Building version $VERSION..."
mkdir -p "$DIST_DIR"

# --- BUILD DEB (in clean staging directory) ---
echo "--- Building DEB Package ---"
DEB_STAGE="$TMP_ROOT/deb"
install -d -m 755 "$DEB_STAGE/DEBIAN" "$DEB_STAGE/lib/systemd/system" "$DEB_STAGE/usr/bin" "$DEB_STAGE/usr/share/migasfree-agent/migasfree_agent"
sed "s/^Version: .*/Version: $VERSION/" "$DEB_DIR/DEBIAN/control" > "$DEB_STAGE/DEBIAN/control"
chmod 644 "$DEB_STAGE/DEBIAN/control"
install -m 755 "$DEB_DIR/DEBIAN/postinst" "$DEB_STAGE/DEBIAN/postinst"
install -m 755 "$DEB_DIR/DEBIAN/prerm" "$DEB_STAGE/DEBIAN/prerm"
install -m 755 "$DEB_DIR/DEBIAN/postrm" "$DEB_STAGE/DEBIAN/postrm"
install -m 644 "$DEB_DIR/lib/systemd/system/migasfree-agent.service" "$DEB_STAGE/lib/systemd/system/migasfree-agent.service"
install -m 755 "$LAUNCHER_SCRIPT" "$DEB_STAGE/usr/bin/migasfree-agent"
cp migasfree_agent/*.py migasfree_agent/py.typed "$DEB_STAGE/usr/share/migasfree-agent/migasfree_agent/"
chmod 644 "$DEB_STAGE/usr/share/migasfree-agent/migasfree_agent/"*.py "$DEB_STAGE/usr/share/migasfree-agent/migasfree_agent/py.typed"
dpkg-deb --root-owner-group --build "$DEB_STAGE" "$DIST_DIR"

# --- BUILD RPM (in clean staging directory) ---
echo "--- Building RPM Package ---"
if command -v rpmbuild >/dev/null 2>&1; then
    RPM_STAGE="$TMP_ROOT/rpm"
    mkdir -p "$RPM_STAGE"/{SOURCES,BUILD,RPMS,SRPMS,tmp}

    cp "$LAUNCHER_SCRIPT" "$RPM_STAGE/SOURCES/migasfree-agent"
    cp "$DEB_DIR/lib/systemd/system/migasfree-agent.service" "$RPM_STAGE/SOURCES/"
    tar -czf "$RPM_STAGE/SOURCES/migasfree_agent.tar.gz" --exclude='__pycache__' --exclude='*.pyc' migasfree_agent

    rpmbuild --define "_topdir $RPM_STAGE" --define "_tmppath $RPM_STAGE/tmp" --define "version $VERSION" -bb "$PROJECT_ROOT/$RPM_DIR/SPECS/migasfree-agent.spec"

    cp "$RPM_STAGE/RPMS/noarch/"*.rpm "$DIST_DIR/"
else
    echo "rpmbuild not found. Skipping RPM build."
fi

echo "Build complete. Packages in $DIST_DIR/"
ls -l "$DIST_DIR/"
