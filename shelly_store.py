#!/usr/bin/env python3
"""Shelly Store — a minimal, glamorous app store for Shelly.

The store is a thin GTK4 / libadwaita frontend over the `shelly` CLI. Every
action (install, remove, upgrade) is delegated to Shelly, so pacman, AUR,
Flatpak and AppImage support stay exactly as Shelly ships them.
"""

import concurrent.futures
import configparser
import glob
import json
import os
import re
import shutil
import subprocess
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

APP_ID = "org.shelly.Store"
VERSION = "1.0.0"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")

CURATED = {
    "Essentials": ["firefox", "thunderbird", "vlc", "keepassxc", "okular", "kcalc", "ark", "spectacle"],
    "Create": ["gimp", "krita", "inkscape", "blender", "kdenlive", "obs-studio", "audacity", "darktable"],
    "Build": ["code", "neovim", "godot", "kdevelop", "qtcreator", "freecad", "kicad", "dbeaver"],
    "Play": ["steam", "lutris", "heroic-games-launcher", "ppsspp", "supertuxkart", "0ad", "retroarch", "prismlauncher"],
    "Work": ["libreoffice-fresh", "calibre", "remmina", "virt-manager", "qbittorrent", "filezilla", "gwenview", "kdeconnect"],
}


# --------------------------------------------------------------------------
# Shelling out to Shelly
# --------------------------------------------------------------------------

def _parse_output(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    frame = re.search(r"\[JSON\](.*?)\[/JSON\]", text, re.S)
    if frame:
        try:
            return json.loads(frame.group(1))
        except json.JSONDecodeError:
            pass
    start = min((i for i in (text.find("["), text.find("{")) if i >= 0), default=-1)
    if start >= 0:
        end = max(text.rfind("]"), text.rfind("}"))
        if end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
    return None


def cli_json(*args, timeout=120):
    result = subprocess.run(
        ["shelly", *args, "-j"],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
    )
    parsed = _parse_output(result.stdout)
    if parsed is None:
        message = (result.stderr or result.stdout or "Shelly command failed").strip()
        raise RuntimeError(message.splitlines()[-1] if message else "Shelly command failed")
    return parsed


def _first_exact(results, query):
    for item in results or []:
        if isinstance(item, dict) and str(item.get("Name", "")).lower() == query.lower():
            return item
    return None


# --------------------------------------------------------------------------
# Desktop entries & icons
# --------------------------------------------------------------------------

def _desktop_dirs():
    return [
        "/usr/share/applications",
        "/usr/local/share/applications",
        "/var/lib/flatpak/exports/share/applications",
        os.path.expanduser("~/.local/share/applications"),
        os.path.expanduser("~/.local/share/flatpak/exports/share/applications"),
    ]


def _read_desktop(path):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            parser.read_file(handle)
    except (configparser.Error, OSError):
        return None
    if not parser.has_section("Desktop Entry"):
        return None
    entry = parser["Desktop Entry"]
    if entry.get("Hidden", "false").lower() == "true":
        return None
    if entry.get("NoDisplay", "false").lower() == "true":
        return None
    icon = (entry.get("Icon") or "").strip()
    name = (entry.get("Name") or "").strip()
    if not icon:
        return None
    return {"name": name, "icon": icon}


class DesktopIndex:
    """Maps packages / desktop ids / app names to desktop icons."""

    def __init__(self):
        self.by_package = {}
        self.by_package_name = {}
        self.by_name = {}
        self.by_id = {}
        self.by_package_path = {}
        self.by_name_path = {}
        self.by_id_path = {}
        self._load()

    def _load(self):
        paths = []
        for directory in _desktop_dirs():
            paths.extend(glob.glob(os.path.join(directory, "*.desktop")))
            paths.extend(glob.glob(os.path.join(directory, "*", "*.desktop")))
        paths = sorted(set(paths))
        entries = {}
        for path in paths:
            entry = _read_desktop(path)
            if entry:
                entries[path] = entry

        owners = {}
        if entries and shutil.which("pacman"):
            try:
                result = subprocess.run(
                    ["pacman", "-Qo", *entries.keys()],
                    capture_output=True, text=True, errors="replace", timeout=30,
                )
                for line in result.stdout.splitlines():
                    if " is owned by " not in line:
                        continue
                    path, owner = line.split(" is owned by ", 1)
                    owners[path.strip()] = owner.split()[0]
            except (OSError, subprocess.SubprocessError):
                pass

        for path, entry in entries.items():
            icon = entry["icon"]
            desktop_id = os.path.basename(path)[:-len(".desktop")]
            package = owners.get(path)
            if package:
                self.by_package[package] = icon
                self.by_package_path[package] = path
                if entry["name"]:
                    self.by_package_name[package] = entry["name"]
            if entry["name"]:
                self.by_name[entry["name"].lower()] = icon
                self.by_name_path[entry["name"].lower()] = path
            self.by_id[desktop_id.lower()] = icon
            self.by_id_path[desktop_id.lower()] = path

    def path_for(self, *keys):
        for key in keys:
            if not key:
                continue
            key = str(key)
            if key in self.by_package_path:
                return self.by_package_path[key]
            low = key.lower()
            if low in self.by_name_path:
                return self.by_name_path[low]
            if low in self.by_id_path:
                return self.by_id_path[low]
        return None

    def icon_for(self, *keys):
        for key in keys:
            if not key:
                continue
            key = str(key)
            if key in self.by_package:
                return self.by_package[key]
            low = key.lower()
            if low in self.by_name:
                return self.by_name[low]
            if low in self.by_id:
                return self.by_id[low]
        return None

    def name_for(self, *keys):
        for key in keys:
            if key and key in self.by_package_name:
                return self.by_package_name[key]
        return None


def theme_paintable(icon, size):
    if not icon:
        return None
    if icon.startswith("/"):
        if os.path.exists(icon):
            try:
                return Gdk.Texture.new_from_filename(icon)
            except GLib.Error:
                pass
        icon = os.path.splitext(os.path.basename(icon))[0]
    display = Gdk.Display.get_default()
    if not display:
        return None
    theme = Gtk.IconTheme.get_for_display(display)
    candidates = [icon, icon.lower(), re.sub(r"[^a-z0-9]+", "-", icon.lower()).strip("-")]
    for candidate in candidates:
        if not candidate or not theme.has_icon(candidate):
            continue
        paintable = theme.lookup_icon(
            candidate, None, size, 1, Gtk.TextDirection.NONE, Gtk.IconLookupFlags(0)
        )
        if paintable:
            return paintable
    return None


def icon_widget(icon, name, size):
    paintable = theme_paintable(icon, size)
    if paintable:
        picture = Gtk.Picture.new_for_paintable(paintable)
        picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        picture.set_can_shrink(True)
        picture.set_size_request(size, size)
        picture.set_halign(Gtk.Align.CENTER)
        return picture

    words = [w for w in re.split(r"[^0-9A-Za-z]+", name or "") if w]
    initials = "".join(w[0] for w in words[:2]).upper() or "?"
    box = Gtk.Box()
    box.add_css_class("avatar")
    box.add_css_class(f"av{sum(ord(c) for c in (name or '?')) % 6}")
    box.set_size_request(size, size)
    box.set_halign(Gtk.Align.CENTER)
    box.set_valign(Gtk.Align.CENTER)
    label = Gtk.Label(label=initials)
    label.add_css_class("avatar-label")
    label.set_halign(Gtk.Align.CENTER)
    label.set_valign(Gtk.Align.CENTER)
    box.append(label)
    return box


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

def format_size(value):
    try:
        size = float(value or 0)
    except (TypeError, ValueError):
        return ""
    if size <= 0:
        return ""
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def fetch_installed():
    desktop = DesktopIndex()

    standard = cli_json("list", "standard", timeout=90)
    try:
        aur = cli_json("list", "aur", timeout=90)
    except Exception:
        aur = []
    aur_names = {item.get("Name") for item in aur if isinstance(item, dict)}

    apps = []
    seen = set()
    names = set()
    backends = {}

    def track(name, backend):
        if name and name not in names:
            names.add(name)
            backends[name] = backend

    def add(name, summary, version, icon, backend, app_id=None, **extra):
        if not name or name in seen or not icon:
            return
        seen.add(name)
        item = {
            "name": name,
            "label": extra.pop("label", None) or desktop.name_for(name) or name,
            "summary": (summary or "").strip(),
            "version": version or "",
            "icon": icon,
            "backend": backend,
            "app_id": app_id or name,
            "installed": True,
        }
        item.update(extra)
        apps.append(item)

    for package in standard:
        if not isinstance(package, dict):
            continue
        name = package.get("Name")
        if package.get("InstallReason") == "Explicit":
            track(name, "aur" if name in aur_names else "standard")
            icon = desktop.icon_for(name)
            if icon:
                add(
                    name,
                    package.get("Description"),
                    package.get("Version"),
                    icon,
                    "aur" if name in aur_names else "standard",
                    size=package.get("InstalledSize") or 0,
                )

    for package in aur:
        if not isinstance(package, dict):
            continue
        name = package.get("Name")
        track(name, "aur")
        icon = desktop.icon_for(name)
        if icon:
            add(name, package.get("Description"), package.get("Version"), icon, "aur")

    try:
        appimages = cli_json("list", "appimage", timeout=45)
    except Exception:
        appimages = []
    if isinstance(appimages, list):
        for appimage in appimages:
            if not isinstance(appimage, dict):
                continue
            name = appimage.get("Name") or appimage.get("Title")
            if not name:
                continue
            track(name, "appimage")
            icon = appimage.get("Icon") or desktop.icon_for(name) or name
            add(
                name,
                appimage.get("Description") or "AppImage application",
                appimage.get("Version"),
                icon,
                "appimage",
                name,
                size=appimage.get("Size") or 0,
            )

    if shutil.which("flatpak"):
        try:
            result = subprocess.run(
                ["flatpak", "list", "--app", "--columns=application,name,version,installation"],
                capture_output=True, text=True, errors="replace", timeout=30,
            )
            for line in result.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) < 2:
                    continue
                app_id, name = parts[0].strip(), parts[1].strip()
                version = parts[2].strip() if len(parts) > 2 else ""
                scope = parts[3].strip() if len(parts) > 3 else "system"
                if not app_id or app_id in seen:
                    continue
                track(name or app_id, "flatpak")
                track(app_id, "flatpak")
                icon = desktop.icon_for(app_id, name)
                if icon:
                    add(name or app_id, "", version, icon, "flatpak", app_id, label=name or app_id, scope=scope)
        except (OSError, subprocess.SubprocessError):
            pass

    apps.sort(key=lambda item: item["name"].lower())
    return {"apps": apps, "names": names, "backends": backends, "desktop": desktop}


def fetch_updates():
    payload = cli_json("list-updates", "all", timeout=240)
    if not isinstance(payload, dict):
        payload = {"Packages": payload if isinstance(payload, list) else []}

    updates = []
    for key, backend in (("Packages", "standard"), ("Aur", "aur"), ("AppImage", "appimage"), ("Flatpak", "flatpak")):
        for entry in payload.get(key) or []:
            if not isinstance(entry, dict):
                continue
            name = entry.get("Name")
            if not name:
                continue
            current = (
                entry.get("CurrentVersion") or entry.get("Current") or entry.get("InstalledVersion") or ""
            )
            new = entry.get("NewVersion") or entry.get("Version") or entry.get("New") or ""
            updates.append(
                {
                    "name": name,
                    "summary": entry.get("Description") or "",
                    "current": current,
                    "new": new,
                    "backend": backend,
                    "size": entry.get("DownloadSize") or entry.get("Size") or 0,
                }
            )
    updates.sort(key=lambda item: item["name"].lower())
    return updates


def search_packages(query):
    results = []
    index = {}

    try:
        standard = cli_json("search", "standard", query, timeout=60)
    except Exception:
        standard = []
    for package in standard or []:
        if not isinstance(package, dict):
            continue
        name = package.get("Name")
        if not name or name in index:
            continue
        package["_backend"] = "standard"
        index[name] = len(results)
        results.append(package)

    try:
        aur = cli_json("search", "aur", query, timeout=90)
    except Exception:
        aur = []
    for package in aur or []:
        if not isinstance(package, dict):
            continue
        name = package.get("Name")
        if not name or name in index:
            continue
        package["_backend"] = "aur"
        index[name] = len(results)
        results.append(package)

    return results


def load_curated():
    queries = [name for names in CURATED.values() for name in names]

    def one(name):
        try:
            results = cli_json("search", "standard", name, timeout=45)
            item = _first_exact(results, name)
            if item:
                item = dict(item)
                item["_backend"] = "standard"
            return name, item
        except Exception:
            return name, None

    found = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for name, item in pool.map(one, queries):
            if item:
                found[name] = item
    return found


def in_background(work, done):
    def runner():
        try:
            result = work()
        except Exception as error:  # surfaced in the UI instead of dying silently
            GLib.idle_add(done, None, error)
            return
        GLib.idle_add(done, result, None)

    threading.Thread(target=runner, daemon=True).start()


# --------------------------------------------------------------------------
# Small widget helpers
# --------------------------------------------------------------------------

def clear(widget):
    if hasattr(widget, "remove_all"):
        widget.remove_all()
        return
    child = widget.get_first_child()
    while child is not None:
        widget.remove(child)
        child = widget.get_first_child()


def make_label(text, css=None, wrap=False, ellipsize=None, max_chars=None, xalign=0.0, lines=0):
    label = Gtk.Label(label=text or "")
    label.set_xalign(xalign)
    if css:
        label.add_css_class(css)
    if wrap:
        label.set_wrap(True)
        label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        if max_chars:
            label.set_width_chars(max_chars)
    if lines:
        label.set_lines(lines)
    if ellipsize:
        label.set_ellipsize(ellipsize)
    if max_chars:
        label.set_max_width_chars(max_chars)
    return label


def make_pill(text, css, on_click=None):
    button = Gtk.Button(label=text)
    button.add_css_class("pill")
    button.add_css_class(css)
    if on_click:
        button.connect("clicked", lambda *_: on_click())
    return button


def make_chip(text, accent=False):
    label = make_label(text, "chip")
    if accent:
        label.add_css_class("chip-accent")
    return label


def make_empty(title, subtitle, icon_name="system-software-install-symbolic"):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.set_halign(Gtk.Align.CENTER)
    box.set_valign(Gtk.Align.CENTER)
    box.set_margin_top(70)
    box.set_margin_bottom(70)
    image = Gtk.Image.new_from_icon_name(icon_name)
    image.set_pixel_size(46)
    image.add_css_class("spinner-dim")
    box.append(image)
    box.append(make_label(title, "empty-title", xalign=0.5))
    box.append(make_label(subtitle, "empty-sub", wrap=True, xalign=0.5, max_chars=40))
    return box


def scrolled(child):
    view = Gtk.ScrolledWindow()
    view.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    view.set_child(child)
    view.set_vexpand(True)
    view.set_hexpand(True)
    return view


def clamp(child, width=1040):
    container = Adw.Clamp(maximum_size=width, tightening_threshold=720)
    container.set_child(child)
    return container


# --------------------------------------------------------------------------
# Operation window
# --------------------------------------------------------------------------

class OperationWindow(Gtk.Window):
    def __init__(self, parent, title, argv, on_success):
        super().__init__(transient_for=parent, modal=True)
        self.set_title(title)
        self.set_default_size(780, 460)
        self.set_hide_on_close(True)
        self._argv = argv
        self._on_success = on_success
        self._done = False
        self._process = None
        self._buffer = Gtk.TextBuffer()

        header = Adw.HeaderBar()
        self.set_titlebar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        content.set_margin_top(16)
        content.set_margin_bottom(16)
        content.set_margin_start(18)
        content.set_margin_end(18)

        status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.spinner = Gtk.Spinner()
        self.spinner.start()
        self.status = make_label("Working…", "row-sub")
        status_row.append(self.spinner)
        status_row.append(self.status)
        content.append(status_row)

        view = Gtk.TextView(buffer=self._buffer)
        view.set_editable(False)
        view.set_cursor_visible(False)
        view.set_monospace(True)
        view.add_css_class("terminal")
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.view = view
        terminal = Gtk.ScrolledWindow()
        terminal.set_child(view)
        terminal.set_vexpand(True)
        terminal.add_css_class("card-surface")
        content.append(terminal)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        footer.set_halign(Gtk.Align.END)
        self.close_button = Gtk.Button(label="Close")
        self.close_button.add_css_class("pill")
        self.close_button.add_css_class("ghost")
        self.close_button.set_sensitive(False)
        self.close_button.connect("clicked", lambda *_: self.close())
        footer.append(self.close_button)
        content.append(footer)

        self.set_child(content)
        self.present()
        GLib.idle_add(self._start)

    def _start(self):
        threading.Thread(target=self._run, daemon=True).start()
        return False

    def _append(self, text):
        self._buffer.insert(self._buffer.get_end_iter(), text)
        mark = self._buffer.create_mark(None, self._buffer.get_end_iter(), False)
        self.view.scroll_mark_onscreen(mark)
        return False

    def _run(self):
        try:
            self._process = subprocess.Popen(
                self._argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                errors="replace",
            )
        except Exception as error:
            GLib.idle_add(self._finish, 1, str(error))
            return

        for line in self._process.stdout:
            line = ANSI.sub("", line).replace("\r", "\n")
            GLib.idle_add(self._append, line)
        code = self._process.wait()
        GLib.idle_add(self._finish, code, "")

    def _finish(self, code, error):
        self._done = True
        self.spinner.stop()
        self.spinner.set_visible(False)
        self.close_button.set_sensitive(True)
        if code == 0:
            self.status.set_label("Finished successfully.")
            if self._on_success:
                self._on_success()
            GLib.timeout_add(700, self._close_if_done)
        else:
            detail = error or f"shelly exited with code {code}"
            self.status.set_label("Failed. " + detail)
            self._append("\n" + detail + "\n")
        return False

    def _close_if_done(self):
        if self._done:
            self.close()
        return False


# --------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------

class StoreWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Shelly")
        self.set_default_size(1180, 800)
        self.set_size_request(940, 640)
        self.add_css_class("shelly-store")

        self.desktop = DesktopIndex()
        self.installed = []
        self.installed_by_name = {}
        self.installed_names = set()
        self.installed_backends = {}
        self.updates = []
        self.updates_by_name = {}
        self.current_page = "discover"
        self.search_token = 0
        self._search_timer = 0
        self._pending = 0
        self._op = None
        self.curated_sections = {}

        self._build_shell()
        self._show_page("discover")
        self.refresh_all()

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

    # -- shell -------------------------------------------------------------

    def _build_shell(self):
        header = Adw.HeaderBar()
        header.set_show_title(True)

        self.brand = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        logo_path = os.path.join(BASE_DIR, "logo.png")
        mark = None
        if os.path.exists(logo_path):
            try:
                mark = Gtk.Image.new_from_paintable(Gdk.Texture.new_from_filename(logo_path))
                mark.set_pixel_size(36)
            except GLib.Error:
                mark = None
        if mark is None:
            mark = Gtk.Box()
            mark.add_css_class("brand-mark")
            star = Gtk.Image.new_from_icon_name("starred-symbolic")
            star.set_pixel_size(20)
            star.set_halign(Gtk.Align.CENTER)
            star.set_valign(Gtk.Align.CENTER)
            mark.append(star)
        self.brand.append(mark)
        self.brand.append(make_label("Shelly", "brand-name"))
        header.pack_start(self.brand)

        self.back_button = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        self.back_button.add_css_class("circle")
        self.back_button.set_tooltip_text("Back")
        self.back_button.set_visible(False)
        self.back_button.connect("clicked", lambda *_: self._go_back())
        header.pack_start(self.back_button)

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text("Search apps and packages")
        self.search_entry.add_css_class("search")
        self.search_entry.set_size_request(380, -1)
        self.search_entry.connect("search-changed", self._on_search_changed)
        self.search_entry.connect("stop-search", lambda *_: self._clear_search())

        self.detail_title = make_label("", "section-title")
        self.title_stack = Gtk.Stack()
        self.title_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.title_stack.add_named(self.search_entry, "search")
        self.title_stack.add_named(self.detail_title, "title")
        header.set_title_widget(self.title_stack)

        self.refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        self.refresh_button.add_css_class("circle")
        self.refresh_button.set_tooltip_text("Refresh (Ctrl+R)")
        self.refresh_button.connect("clicked", lambda *_: self.refresh_all())
        header.pack_end(self.refresh_button)

        self.toast_overlay = Adw.ToastOverlay()

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        body.set_vexpand(True)
        body.append(self._build_sidebar())

        self.nav_view = Adw.NavigationView()
        self.nav_view.set_hexpand(True)
        self.nav_view.set_vexpand(True)
        self.nav_view.connect("popped", self._on_popped)
        body.append(self.nav_view)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.append(header)
        root.append(body)
        root.set_vexpand(True)
        self.toast_overlay.set_child(root)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_vexpand(True)
        self.stack.add_named(self._build_discover(), "discover")
        self.stack.add_named(self._build_installed(), "installed")
        self.stack.add_named(self._build_updates(), "updates")
        self.stack.add_named(self._build_search(), "search")

        main_page = Adw.NavigationPage(child=self._build_main_area(), title="Shelly", tag="main")
        self.nav_view.push(main_page)

        self.set_content(self.toast_overlay)

    def _build_sidebar(self):
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sidebar.add_css_class("sidebar")
        sidebar.set_size_request(236, -1)

        self.nav_buttons = {}
        for key, title, icon_name in (
            ("discover", "Discover", "starred-symbolic"),
            ("installed", "Installed", "applications-system-symbolic"),
            ("updates", "Updates", "system-software-update-symbolic"),
        ):
            button = Gtk.Button()
            button.add_css_class("nav")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=11)
            image = Gtk.Image.new_from_icon_name(icon_name)
            image.set_pixel_size(18)
            row.append(image)
            row.append(make_label(title, None))
            row.get_last_child().set_hexpand(True)
            row.get_last_child().set_xalign(0.0)
            if key == "updates":
                self.nav_update_count = make_label("", "nav-count")
                self.nav_update_count.set_visible(False)
                row.append(self.nav_update_count)
            button.set_child(row)
            button.connect("clicked", lambda _b, k=key: self._show_page(k))
            sidebar.append(button)
            self.nav_buttons[key] = button
        return sidebar

    def _build_main_area(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.set_vexpand(True)
        box.append(self.stack)
        return box

    # -- pages -------------------------------------------------------------

    def _page_shell(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        outer.set_margin_top(6)
        outer.set_margin_bottom(30)
        outer.set_margin_start(28)
        outer.set_margin_end(28)
        return outer

    def _page_header(self, title, subtitle):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text.set_hexpand(True)
        text.append(make_label(title, "page-title"))
        sub_label = make_label(subtitle, "page-sub")
        text.append(sub_label)
        row.append(text)
        return row, sub_label

    def _build_discover(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        inner.set_margin_top(10)
        inner.set_margin_bottom(30)
        inner.set_margin_start(28)
        inner.set_margin_end(28)

        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        hero.add_css_class("hero")
        hero_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        hero_text.set_hexpand(True)
        hero_text.append(make_label("Apps that make your desktop yours.", "hero-title", wrap=True))
        hero.append(hero_text)
        self.hero_pill = Gtk.Button(label="Everything up to date")
        self.hero_pill.add_css_class("hero-pill")
        self.hero_pill.set_valign(Gtk.Align.CENTER)
        self.hero_pill.connect("clicked", lambda *_: self._show_page("updates"))
        hero.append(self.hero_pill)
        inner.append(hero)

        self.curated_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        inner.append(self.curated_box)

        for section, names in CURATED.items():
            block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            heading.append(make_label(section, "section-title"))
            block.append(heading)

            status = Gtk.Label(label="Loading…")
            status.add_css_class("row-meta")
            block.append(status)

            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_homogeneous(True)
            flow.set_min_children_per_line(2)
            flow.set_max_children_per_line(5)
            flow.set_column_spacing(12)
            flow.set_row_spacing(12)
            flow.set_valign(Gtk.Align.START)
            block.append(flow)
            self.curated_sections[section] = (status, flow, names, [])
            inner.append(block)

        page.append(scrolled(clamp(inner)))
        in_background(load_curated, self._on_curated)
        return page

    def _build_installed(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        inner = self._page_shell()
        header, self.installed_subtitle = self._page_header("Installed", "")
        inner.append(header)

        self.installed_loading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        spinner = Gtk.Spinner()
        spinner.start()
        self.installed_loading.append(spinner)
        self.installed_loading.append(make_label("Scanning installed apps…", "row-sub"))
        inner.append(self.installed_loading)

        self.installed_list = Gtk.ListBox()
        self.installed_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.installed_list.add_css_class("clean-list")
        inner.append(self.installed_list)
        self.installed_empty = make_empty("Nothing installed yet", "Apps you install will show up here.")
        self.installed_empty.set_visible(False)
        inner.append(self.installed_empty)

        page.append(scrolled(clamp(inner)))
        return page

    def _build_updates(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        inner = self._page_shell()
        header, self.updates_subtitle = self._page_header("Updates", "")
        self.update_all_button = make_pill("Update all", "install", self._confirm_update_all)
        self.update_all_button.set_valign(Gtk.Align.CENTER)
        self.update_all_button.set_visible(False)
        header.append(self.update_all_button)
        inner.append(header)

        self.updates_loading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        spinner = Gtk.Spinner()
        spinner.start()
        self.updates_loading.append(spinner)
        self.updates_loading.append(make_label("Checking for updates…", "row-sub"))
        inner.append(self.updates_loading)

        self.updates_list = Gtk.ListBox()
        self.updates_list.set_selection_mode(Gtk.SelectionMode.NONE)
        inner.append(self.updates_list)
        self.updates_empty = make_empty("You're all set", "No updates available right now.", "emblem-ok-symbolic")
        self.updates_empty.set_visible(False)
        inner.append(self.updates_empty)

        page.append(scrolled(clamp(inner)))
        return page

    def _build_search(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        inner = self._page_shell()
        header, self.search_subtitle = self._page_header("Search", "")
        inner.append(header)

        self.search_loading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        spinner = Gtk.Spinner()
        spinner.start()
        self.search_loading.append(spinner)
        self.search_loading.append(make_label("Searching…", "row-sub"))
        inner.append(self.search_loading)

        self.search_flow = Gtk.FlowBox()
        self.search_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.search_flow.set_homogeneous(True)
        self.search_flow.set_min_children_per_line(2)
        self.search_flow.set_max_children_per_line(5)
        self.search_flow.set_column_spacing(12)
        self.search_flow.set_row_spacing(12)
        self.search_flow.set_valign(Gtk.Align.START)
        inner.append(self.search_flow)

        self.search_empty = make_empty("No matches", "Try another name or a shorter query.")
        self.search_empty.set_visible(False)
        inner.append(self.search_empty)

        page.append(scrolled(clamp(inner)))
        return page

    # -- navigation --------------------------------------------------------

    def _show_page(self, page):
        self.search_token += 1
        if self._search_timer:
            GLib.source_remove(self._search_timer)
            self._search_timer = 0
        self.search_entry.set_text("")
        self.current_page = page
        self.stack.set_visible_child_name(page)
        for key, button in self.nav_buttons.items():
            if key == page:
                button.add_css_class("active")
            else:
                button.remove_css_class("active")

    def _clear_search(self):
        self.search_entry.set_text("")
        self._show_page(self.current_page)

    def _on_search_changed(self, entry):
        query = entry.get_text().strip()
        if self._search_timer:
            GLib.source_remove(self._search_timer)
            self._search_timer = 0
        if not query:
            self.search_token += 1
            self.stack.set_visible_child_name(self.current_page)
            for key, button in self.nav_buttons.items():
                if key == self.current_page:
                    button.add_css_class("active")
                else:
                    button.remove_css_class("active")
            return
        self.search_token += 1
        for button in self.nav_buttons.values():
            button.remove_css_class("active")
        self._search_timer = GLib.timeout_add(320, self._start_search, query)

    def _start_search(self, query):
        self._search_timer = 0
        if self.search_entry.get_text().strip() != query:
            return False
        self.stack.set_visible_child_name("search")
        self.search_subtitle.set_label(f"Results for “{query}”")
        clear(self.search_flow)
        self.search_flow.set_visible(True)
        self.search_empty.set_visible(False)
        self.search_loading.set_visible(True)
        token = self.search_token
        in_background(lambda: search_packages(query), lambda results, error: self._on_search_results(token, results, error))
        return False

    def _on_search_results(self, token, results, error):
        if token != self.search_token:
            return
        self.search_loading.set_visible(False)
        clear(self.search_flow)
        if not results:
            self.search_flow.set_visible(False)
            self.search_empty.set_visible(True)
            self.search_subtitle.set_label("No matches" if not error else "Search failed")
            return
        self.search_flow.set_visible(True)
        self.search_empty.set_visible(False)
        self.search_subtitle.set_label(f"{len(results)} result{'s' if len(results) != 1 else ''}")
        for package in results:
            self.search_flow.append(self._make_card(self._search_item(package)))

    def _search_item(self, package):
        name = package.get("Name", "")
        installed = self.installed_by_name.get(name)
        is_installed = name in self.installed_names
        item = {
            "name": name,
            "label": (installed or {}).get("label") or name,
            "summary": package.get("Description") or (installed or {}).get("summary", ""),
            "version": package.get("Version") or (installed or {}).get("version", ""),
            "icon": (installed or {}).get("icon") or self.desktop.icon_for(name) or name,
            "backend": (installed or {}).get("backend")
            or self.installed_backends.get(name)
            or package.get("_backend", "standard"),
            "app_id": (installed or {}).get("app_id") or name,
            "installed": is_installed,
            "size": package.get("Size") or package.get("InstalledSize") or 0,
            "url": package.get("Url") or "",
            "licenses": package.get("Licenses") or [],
            "raw": package,
        }
        return item

    def _card_item(self, item):
        card = Gtk.Button()
        card.add_css_class("app-card")
        card.set_size_request(182, 176)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content.set_halign(Gtk.Align.CENTER)
        content.append(icon_widget(item.get("icon"), item.get("name", ""), 58))
        content.append(
            make_label(item.get("label") or item.get("name", ""), "card-name",
                       ellipsize=Pango.EllipsizeMode.END, max_chars=18, xalign=0.5)
        )
        content.append(
            make_label(
                item.get("summary") or "No description",
                "card-sum", wrap=True, max_chars=20, xalign=0.5, lines=2,
            )
        )
        card.set_child(content)
        card.connect("clicked", lambda *_: self.show_detail(item))
        return card

    # kept as an alias so card creation reads the same in both lists
    _make_card = _card_item

    # -- installed / updates rendering ------------------------------------

    def _on_curated(self, found, error):
        if not found:
            for status, _flow, _names, _cards in self.curated_sections.values():
                status.set_label("Recommendations are unavailable right now.")
            return
        for section, (status, flow, names, _cards) in self.curated_sections.items():
            status.set_visible(False)
            for name in names:
                package = found.get(name)
                if package:
                    flow.append(self._make_card(self._search_item(package)))

    def _on_installed(self, payload, error):
        self._pending = max(0, self._pending - 1)
        if payload:
            self.installed = payload["apps"]
            self.installed_names = payload["names"]
            self.installed_backends = payload["backends"]
            self.desktop = payload["desktop"]
            self.installed_by_name = {app["name"]: app for app in self.installed}
        self.installed_loading.set_visible(False)
        clear(self.installed_list)
        if not self.installed:
            self.installed_empty.set_visible(True)
        else:
            self.installed_empty.set_visible(False)
            for app in self.installed:
                self.installed_list.append(self._make_installed_row(app))
        self.installed_subtitle.set_label(
            f"{len(self.installed)} app{'s' if len(self.installed) != 1 else ''}" if self.installed else ""
        )
        self._finish_refresh()

    def _on_updates(self, updates, error):
        self._pending = max(0, self._pending - 1)
        if updates is not None:
            self.updates = updates
            self.updates_by_name = {item["name"]: item for item in updates}
        self.updates_loading.set_visible(False)
        clear(self.updates_list)
        count = len(self.updates)
        self.update_all_button.set_visible(count > 0)
        self.updates_empty.set_visible(count == 0 and not error)
        if count:
            for update in self.updates:
                self.updates_list.append(self._make_update_row(update))
            self.updates_subtitle.set_label(f"{count} update{'s' if count != 1 else ''} available")
            self.hero_pill.set_label(f"{count} update{'s' if count != 1 else ''} ready")
        else:
            self.updates_subtitle.set_label("Everything is up to date." if not error else "Could not check for updates.")
            self.hero_pill.set_label("Everything up to date")
        self.nav_update_count.set_label(str(count) if count else "")
        self.nav_update_count.set_visible(bool(count))
        self._finish_refresh()

    def _make_installed_row(self, app):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)

        open_button = Gtk.Button()
        open_button.add_css_class("row-button")
        open_button.set_hexpand(True)
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        content.append(icon_widget(app.get("icon"), app["name"], 44))
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_hexpand(True)
        text.append(make_label(app.get("label") or app["name"], "row-name", ellipsize=Pango.EllipsizeMode.END, max_chars=32))
        text.append(
            make_label(app.get("summary") or "Installed application", "row-sub",
                       ellipsize=Pango.EllipsizeMode.END, max_chars=64)
        )
        content.append(text)
        version = make_label(app.get("version", ""), "row-meta")
        version.set_valign(Gtk.Align.CENTER)
        content.append(version)
        open_button.set_child(content)
        open_button.connect("clicked", lambda *_: self.show_detail(app))
        row.append(open_button)

        remove_button = make_pill("Remove", "danger", lambda: self._confirm_remove(app))
        remove_button.set_valign(Gtk.Align.CENTER)
        row.append(remove_button)

        wrapper = Gtk.ListBoxRow()
        wrapper.set_activatable(False)
        wrapper.set_child(row)
        return wrapper

    def _make_update_row(self, update):
        row = Gtk.Button()
        row.add_css_class("row-button")
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        app = self.installed_by_name.get(update["name"], {})
        content.append(icon_widget(app.get("icon") or self.desktop.icon_for(update["name"]), update["name"], 40))
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_hexpand(True)
        text.append(make_label(app.get("label") or update["name"], "row-name", ellipsize=Pango.EllipsizeMode.END, max_chars=32))
        text.append(
            make_label(update.get("summary") or "Package update", "row-sub",
                       ellipsize=Pango.EllipsizeMode.END, max_chars=60)
        )
        content.append(text)
        version = make_label(f"{update['current']}  →  {update['new']}", "row-meta")
        version.set_valign(Gtk.Align.CENTER)
        content.append(version)
        size = format_size(update.get("size"))
        if size:
            content.append(make_label(size, "row-meta"))
        row.set_child(content)
        row.connect("clicked", lambda *_: self.show_detail(self._update_detail_item(update)))
        wrapper = Gtk.ListBoxRow()
        wrapper.set_activatable(False)
        wrapper.set_child(row)
        return wrapper

    def _update_detail_item(self, update):
        installed = self.installed_by_name.get(update["name"], {})
        return {
            "name": update["name"],
            "label": installed.get("label") or update["name"],
            "summary": update.get("summary") or installed.get("summary", ""),
            "version": update.get("new") or installed.get("version", ""),
            "icon": installed.get("icon") or self.desktop.icon_for(update["name"]) or update["name"],
            "backend": installed.get("backend") or update.get("backend", "standard"),
            "installed": bool(installed),
            "update": update,
        }

    # -- detail ------------------------------------------------------------

    def show_detail(self, item):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        inner.set_margin_top(8)
        inner.set_margin_bottom(34)
        inner.set_margin_start(32)
        inner.set_margin_end(32)

        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        hero.append(icon_widget(item.get("icon"), item["name"], 96))
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        text.set_hexpand(True)
        text.append(make_label(item.get("label") or item["name"], "detail-name", wrap=True))
        text.append(make_label(item.get("summary") or "No description available.", "detail-sum", wrap=True))

        chips = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        chips.set_margin_top(6)
        if item.get("version"):
            chips.append(make_chip(item["version"]))
        if item.get("installed"):
            chips.append(make_chip("Installed"))
        size = format_size(item.get("size")) or format_size((item.get("raw") or {}).get("InstalledSize"))
        if size:
            chips.append(make_chip(size))
        update = item.get("update") or self.updates_by_name.get(item["name"])
        if update and update.get("new"):
            chips.append(make_chip(f"Update {update['current']} → {update['new']}", accent=True))
        text.append(chips)
        hero.append(text)

        action = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        action.set_valign(Gtk.Align.CENTER)
        if item.get("installed"):
            if self.desktop.path_for(item.get("app_id"), item["name"], item.get("label")):
                action.append(make_pill("Open", "install", lambda: self._open_app(item)))
            action.append(make_pill("Uninstall", "danger", lambda: self._confirm_remove(item)))
        else:
            action.append(make_pill("Install", "install", lambda: self._install(item)))
        hero.append(action)
        inner.append(hero)

        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        details.add_css_class("card-surface")
        details.append(make_label("Details", "section-title"))
        raw = item.get("raw") or {}
        rows = [
            ("Version", item.get("version") or raw.get("Version")),
            ("Size", size),
            ("Licenses", ", ".join(item.get("licenses") or raw.get("Licenses") or [])),
            ("Homepage", item.get("url") or raw.get("Url")),
        ]
        for title, value in rows:
            if not value:
                continue
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            key_label = make_label(title, "row-sub")
            key_label.set_size_request(110, -1)
            value_label = make_label(str(value), "row-meta", wrap=True)
            value_label.set_hexpand(True)
            value_label.set_xalign(0.0)
            line.append(key_label)
            line.append(value_label)
            details.append(line)
        inner.append(details)

        page.append(scrolled(clamp(inner, 860)))
        nav_page = Adw.NavigationPage(child=page, title=item["name"])
        self.detail_title.set_label(item.get("label") or item["name"])
        self.title_stack.set_visible_child_name("title")
        self.brand.set_visible(False)
        self.back_button.set_visible(True)
        self.nav_view.push(nav_page)

    def _go_back(self):
        if self.nav_view.get_navigation_stack().get_n_items() > 1:
            self.nav_view.pop()

    def _on_popped(self, *_args):
        if self.nav_view.get_navigation_stack().get_n_items() <= 1:
            self.title_stack.set_visible_child_name("search")
            self.brand.set_visible(True)
            self.back_button.set_visible(False)

    # -- actions -----------------------------------------------------------

    def _open_app(self, item):
        path = self.desktop.path_for(item.get("app_id"), item["name"], item.get("label"))
        try:
            info = Gio.DesktopAppInfo.new_from_filename(path) if path else None
            if info is None:
                raise GLib.Error("no desktop entry")
            info.launch(None, None)
        except GLib.Error:
            self.toast_overlay.add_toast(Adw.Toast.new("Could not open this app"))

    def _start_operation(self, title, argv, message):
        if self._op is not None and not self._op._done:
            self._op.present()
            return
        self._op = OperationWindow(self, title, argv, lambda: self._after_action(message))

    def _install(self, item):
        backend = item.get("backend", "standard")
        name = item.get("label") or item["name"]
        self._start_operation(
            f"Installing {name}",
            ["pkexec", "shelly", "install", backend, item["name"], "--no-confirm"],
            f"{name} installed",
        )

    def _confirm_remove(self, item):
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=f"Uninstall {item.get('label') or item['name']}?",
            body="The app and the files it installed will be removed.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Uninstall")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, response: self._remove(item) if response == "remove" else None)
        dialog.present()

    def _remove(self, item):
        backend = item.get("backend", "standard")
        if backend == "flatpak":
            argv = ["flatpak", "uninstall", "-y", item.get("app_id") or item["name"]]
            if item.get("scope") == "system":
                argv.insert(0, "pkexec")
        elif backend == "appimage":
            argv = ["shelly", "remove", "appimage", item.get("app_id") or item["name"], "--no-confirm"]
        elif backend == "aur":
            argv = ["pkexec", "shelly", "remove", "aur", item["name"], "--no-confirm"]
        else:
            argv = ["pkexec", "shelly", "remove", "standard", item["name"], "--no-confirm"]
        name = item.get("label") or item["name"]
        self._start_operation(f"Uninstalling {name}", argv, f"{name} removed")

    def _confirm_update_all(self):
        count = len(self.updates)
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=f"Update {count} package{'s' if count != 1 else ''}?",
            body="Shelly will upgrade repository, AUR, Flatpak and AppImage packages together.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("update", "Update all")
        dialog.set_response_appearance("update", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("update")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, response: self._update_all() if response == "update" else None)
        dialog.present()

    def _update_all(self):
        self._start_operation(
            "Updating the system",
            ["pkexec", "shelly", "upgrade", "all", "--no-confirm"],
            "Updates installed",
        )

    def _after_action(self, message):
        if self.nav_view.get_navigation_stack().get_n_items() > 1:
            self.nav_view.pop_to_tag("main")
        self.toast_overlay.add_toast(Adw.Toast.new(message))
        self.refresh_all()

    # -- refresh -----------------------------------------------------------

    def refresh_all(self):
        if self._pending:
            return
        self._pending = 2
        self.refresh_button.set_sensitive(False)
        self.installed_loading.set_visible(True)
        self.updates_loading.set_visible(True)
        in_background(fetch_installed, self._on_installed)
        in_background(fetch_updates, self._on_updates)

    def _finish_refresh(self):
        if self._pending == 0:
            self.refresh_button.set_sensitive(True)

    # -- keyboard ----------------------------------------------------------

    def _on_key(self, _ctrl, keyval, _code, state):
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if keyval == Gdk.KEY_Escape:
            if self.nav_view.get_navigation_stack().get_n_items() > 1:
                self._go_back()
            elif self.search_entry.get_text():
                self._clear_search()
            return True
        if ctrl and keyval in (Gdk.KEY_f, Gdk.KEY_F):
            self.search_entry.grab_focus()
            return True
        if ctrl and keyval in (Gdk.KEY_r, Gdk.KEY_R):
            self.refresh_all()
            return True
        if ctrl and keyval in (Gdk.KEY_q, Gdk.KEY_Q):
            self.get_application().quit()
            return True
        return False


# --------------------------------------------------------------------------
# Application
# --------------------------------------------------------------------------

class StoreApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.connect("activate", self._on_activate)

    def _on_activate(self, *_args):
        window = self.get_active_window()
        if window is None:
            window = StoreWindow(self)
        window.present()

    def do_startup(self):
        Adw.Application.do_startup(self)
        Gtk.Window.set_default_icon_name("org.shelly.Store")
        css = os.path.join(BASE_DIR, "style.css")
        if os.path.exists(css):
            provider = Gtk.CssProvider()
            provider.load_from_path(css)
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(),
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )


def main():
    GLib.set_application_name("Shelly")
    GLib.set_prgname("shelly-store")
    app = StoreApp()
    return app.run(None)


if __name__ == "__main__":
    raise SystemExit(main())
