%{!?version: %define version 1.5.0}
%{!?_unitdir: %define _unitdir /usr/lib/systemd/system}
Name:           migasfree-agent
Version:        %{version}
Release:        1%{?dist}
Summary:        Multi-protocol TCP Tunnel Agent

License:        GPLv3
URL:            https://github.com/migasfree/migasfree-agent

Source0:        migasfree-agent
Source1:        migasfree-agent.service
Source2:        migasfree_agent.tar.gz

BuildArch:      noarch
Requires:       python3 >= 3.6, python3-requests, python3-websockets, migasfree-client

%description
Agent to facilitate remote access via SSH, VNC, RDP through a WebSocket tunnel.

%prep
# No prep needed as we are using direct sources

%build
# No build steps for python script

%install
rm -rf $RPM_BUILD_ROOT
mkdir -p $RPM_BUILD_ROOT/usr/bin
mkdir -p $RPM_BUILD_ROOT/usr/share/migasfree-agent
mkdir -p $RPM_BUILD_ROOT%{_unitdir}

install -m 755 %{SOURCE0} $RPM_BUILD_ROOT/usr/bin/migasfree-agent
tar -xzf %{SOURCE2} -C $RPM_BUILD_ROOT/usr/share/migasfree-agent
chmod 755 $RPM_BUILD_ROOT/usr/share/migasfree-agent/migasfree_agent
chmod 644 $RPM_BUILD_ROOT/usr/share/migasfree-agent/migasfree_agent/*.py $RPM_BUILD_ROOT/usr/share/migasfree-agent/migasfree_agent/py.typed
install -m 644 %{SOURCE1} $RPM_BUILD_ROOT%{_unitdir}/migasfree-agent.service

%files
%defattr(-,root,root,-)
/usr/bin/migasfree-agent
/usr/share/migasfree-agent
%{_unitdir}/migasfree-agent.service

%post
# Environment check: Skip if systemd is not active (e.g., during docker build)
if [ ! -d /run/systemd/system ]; then
    echo "Container environment detected: skipping"
else
    systemctl daemon-reload >/dev/null 2>&1 || :
    systemctl enable migasfree-agent >/dev/null 2>&1 || :
    if systemctl is-active migasfree-agent >/dev/null 2>&1; then
        systemctl restart migasfree-agent >/dev/null 2>&1 || :
    else
        systemctl start migasfree-agent >/dev/null 2>&1 || :
    fi
fi

%preun
if [ $1 -eq 0 ]; then
    if [ -d /run/systemd/system ]; then
        # Package removal, not upgrade
        systemctl stop migasfree-agent >/dev/null 2>&1 || :
        systemctl disable migasfree-agent >/dev/null 2>&1 || :
    fi
    rm -rf /usr/share/migasfree-agent/migasfree_agent/__pycache__
fi

%postun
if [ -d /run/systemd/system ]; then
    systemctl daemon-reload >/dev/null 2>&1 || :
fi

%changelog
* Tue Dec 15 2026 Alberto Gacías <alberto@migasfree.org> - 1.5.0-1
- Modularize migasfree_agent package, harden TLS/mTLS (Verify_Hostname) and Windows execution, and improve concurrency/resilience

* Mon Aug 10 2026 Alberto Gacías <alberto@migasfree.org> - 1.4.1-1
- Enable systemd service upon package installation

* Sat Dec 14 2024 Alberto Gacías <alberto@migasfree.org> - 1.0.0-1
- Initial package
