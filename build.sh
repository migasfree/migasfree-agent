#!/bin/bash
set -e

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

echo "Building version $VERSION..."
mkdir -p "$DIST_DIR"

# --- BUILD DEB (in clean staging directory) ---
echo "--- Building DEB Package ---"
DEB_STAGE="$TMP_ROOT/deb"
cp -a "$DEB_DIR" "$DEB_STAGE"
sed -i "s/^Version: .*/Version: $VERSION/" "$DEB_STAGE/DEBIAN/control"
chmod 755 "$DEB_STAGE/DEBIAN/postinst" "$DEB_STAGE/DEBIAN/prerm"
mkdir -p "$DEB_STAGE/usr/bin"
cp migasfree_agent/agent.py "$DEB_STAGE/usr/bin/migasfree-agent"
chmod 755 "$DEB_STAGE/usr/bin/migasfree-agent"
dpkg-deb --root-owner-group --build "$DEB_STAGE" "$DIST_DIR"

# --- BUILD RPM (in clean staging directory) ---
echo "--- Building RPM Package ---"
if command -v rpmbuild >/dev/null 2>&1; then
    RPM_STAGE="$TMP_ROOT/rpm"
    mkdir -p "$RPM_STAGE"/{SOURCES,BUILD,RPMS,SRPMS,tmp}

    cp migasfree_agent/agent.py "$RPM_STAGE/SOURCES/migasfree-agent"
    cp "$DEB_DIR/lib/systemd/system/migasfree-agent.service" "$RPM_STAGE/SOURCES/"

    rpmbuild --define "_topdir $RPM_STAGE" --define "_tmppath $RPM_STAGE/tmp" --define "version $VERSION" -bb "$PROJECT_ROOT/$RPM_DIR/SPECS/migasfree-agent.spec"

    cp "$RPM_STAGE/RPMS/noarch/"*.rpm "$DIST_DIR/"
else
    echo "rpmbuild not found. Skipping RPM build."
fi

echo "Build complete. Packages in $DIST_DIR/"
ls -l "$DIST_DIR/"
