# Meson installs with --prefix=/usr (-Dpython.install_env=prefix), so derive
# the target path with base/platbase overridden rather than using the build
# interpreter's default prefix (which is /usr/local on Fedora's Python).
%global pythondir %(python3 -c "import sysconfig; print(sysconfig.get_path('purelib', vars={'base':'/usr','platbase':'/usr'}))")

Name:           pac-manager
Version:        5.0.2
Release:        1%{?dist}
Summary:        Modern Linux connection manager for SSH, RDP, VNC, Telnet, MOSH

License:        GPL-3.0-or-later
URL:            https://github.com/perseo22/pacmanager
Source0:        https://github.com/perseo22/pacmanager/archive/refs/tags/v%{version}.tar.gz

BuildArch:      noarch

BuildRequires:  gettext
BuildRequires:  meson
BuildRequires:  ninja-build
BuildRequires:  python3-devel
BuildRequires:  python3-gobject
BuildRequires:  python3-pyyaml
BuildRequires:  python3-cryptography
BuildRequires:  gtk4-devel
BuildRequires:  libadwaita-devel
BuildRequires:  vte291-gtk4-devel

Requires:       python3
Requires:       python3-gobject
Requires:       python3-pyyaml
Requires:       python3-cryptography
Requires:       gtk4
Requires:       libadwaita
Requires:       vte291-gtk4

Recommends:     gtksourceview5
Recommends:     openssh-clients
Recommends:     mosh
Recommends:     freerdp
Recommends:     tigervnc
Recommends:     keepassxc

%description
PAC Manager keeps a tree of saved connection profiles (SSH, local shell,
RDP, VNC, Telnet, MOSH, custom commands), groups them, and opens sessions
in tabs and recursive split panes. It supports Expect-style automation,
cluster broadcasting, session logging, port forwarding, variable
substitution, secret storage, and import from Old PAC Manager 4.x
configurations.

%prep
%autosetup -n pacmanager-%{version}

%build
# Prefer /usr/bin/python3 for the generated shebangs; on merged-/usr systems
# PATH may resolve python3 through /usr/sbin, which yields script Requires on
# a path no RPM owns.
export PATH="%{_bindir}:$PATH"
meson setup build \
  --prefix=%{_prefix} \
  --libdir=%{_libdir} \
  --buildtype=release \
  -Dpython.install_env=prefix \
  -Dpython.bytecompile=0
meson compile -C build

%install
meson install -C build --destdir %{buildroot}
install -Dm644 LICENSE %{buildroot}%{_datadir}/licenses/%{name}/LICENSE

%files
%{_bindir}/pac
%{_bindir}/pac-manager
%{pythondir}/pac_manager
%{_datadir}/applications/org.pacmanager.PACManager.desktop
%{_datadir}/metainfo/org.pacmanager.PACManager.metainfo.xml
%{_datadir}/icons/hicolor/*
%{_datadir}/locale/*
%{_mandir}/man1/pac.1*
%{_datadir}/pac-manager
%{_datadir}/licenses/%{name}/LICENSE

%changelog
* Sat Jan 02 2027 perseo22 <perseo22@users.noreply.github.com> - 5.0.2-1
- Add a preference for left/right connections sidebar placement
- Compact shared GTK4 title bars, including Tab Overview
- Fix Ctrl+mouse-wheel terminal zoom and zoom reset
- Fix a crash when switching the sidebar side on an open window
- Refresh translations for new strings (Arabic untouched)

* Fri Jan 01 2027 perseo22 <perseo22@users.noreply.github.com> - 5.0.1-1
- Groups now always appear above connections in the connection tree
- Existing manual order is preserved within groups and connections

* Fri Jan 01 2027 perseo22 <perseo22@users.noreply.github.com> - 5.0.0-1
- Initial release of PAC Manager 5.0.0
