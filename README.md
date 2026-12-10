<p align="center"><img src="logo.png" width="104" alt="Shelly logo"></p>

<h1 align="center">Shelly Store</h1>

<p align="center">A minimal, glamorous app store for Arch-based Linux.</p>

<p align="center">
  <a href="https://github.com/touhidsiddiqueeraj-bit/shelly-store/actions/workflows/ci.yml"><img src="https://github.com/touhidsiddiqueeraj-bit/shelly-store/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

Shelly Store is a frontend over [Shelly](https://github.com/Seafoam-Labs/Shelly-ALPM),
so it keeps the real package backends (pacman repositories, AUR, Flatpak,
AppImage) but presents one clean store: no "system vs Flatpak" sections, no
source badges, no clutter.

![Discover](screenshot-discover.png)

## Features

- **Discover** — curated app collections, resolved live from Shelly.
- **Installed** — one list of apps with human names, icons, and one-click
  uninstall.
- **Updates** — every backend's updates in one list, with an "Update all" action.
- **Search** — repository + AUR results in one grid.
- **App details** — one action, version, size, license and homepage.
- **Live operation log** — installs, removals and upgrades stream into a progress
  dialog; success toasts and list refreshes are automatic.

Keyboard: `Ctrl+F` search, `Ctrl+R` refresh, `Esc` back/clear, `Ctrl+Q` quit.

## Requirements

- Shelly CLI (`shelly`) and its package backends.
- Python 3 with PyGObject, GTK 4 and libadwaita 1.
- `pkexec` for privileged package operations (Shelly's Polkit policy is used).

## Run

```bash
./shelly-store
```

or:

```bash
python3 shelly_store.py
```

The app loads `style.css` and `logo.png` from its own directory.

## Install a launcher

Install the icon and desktop entry for your user:

```bash
mkdir -p ~/.local/share/icons/hicolor/scalable/apps ~/.local/share/applications
cp logo.svg ~/.local/share/icons/hicolor/scalable/apps/org.shelly.Store.svg
cp shelly-store.desktop ~/.local/share/applications/
gtk-update-icon-cache -f -t ~/.local/share/icons/hicolor
update-desktop-database ~/.local/share/applications
```

The desktop entry's `Exec=` points at this checkout; adjust it if you move the
project.

## CI/CD

`.github/workflows/ci.yml` runs a syntax check and the data-layer self-check on
every push and pull request. Pushing a `v*` tag builds a source bundle and
publishes it as a GitHub release.

## Notes

- The UI intentionally hides which backend owns a package. Backend selection
  still happens automatically for actions: repository, AUR, Flatpak (via
  `flatpak uninstall` when Shelly's Flatpak backend is absent), and AppImage.
- Flatpak apps are read from `flatpak list`; they appear in Installed and can be
  removed. Searching Flatpak catalogs requires `shelly-flatpak-backend`.
- Installed lists only explicit packages that expose a desktop entry, so
  libraries and drivers stay out of the store.
- A separate frontend, not a fork of Shelly's Zig UI. It lives beside the cloned
  `Shelly-ALPM` source and depends on the installed `shelly` binary.
