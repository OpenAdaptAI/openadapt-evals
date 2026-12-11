"""Zero-KVM parallel Linux desktop sandbox manager for Google Colab and Ubuntu.

Google Colab runtimes do not expose ``/dev/kvm`` or privileged ``dockerd``, so
nested Windows/Ubuntu VMs are impractical. Instead, this module runs N isolated
Linux desktop environments concurrently on a single Ubuntu/Colab host using:

- Per-worker ``Xvfb`` displays (``:10`` .. ``:10+N-1``) with independent
  resolution and DPI.
- Per-worker isolated ``$HOME``, ``$XDG_CONFIG_HOME``, ``$XDG_DATA_HOME``,
  ``$TMPDIR``, and copy-on-write seeded app profile directories (<1s reset).
- Declarative GTK3 ``settings.ini`` and ``.Xresources`` injection for light,
  dark, and high-contrast themes plus font scaling.
- ``openbox`` window manager + ``wmctrl``/``xdotool`` geometry and focus setup.

All configuration is data-driven from :class:`DisplayThemeConfig` and
:class:`DesktopStateConfig` (no per-app code in the runtime).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from openadapt_evals.prism.schema import DesktopStateConfig, DisplayThemeConfig


@dataclass(frozen=True)
class DesktopWorkerSpec:
    """Isolated desktop worker slot on a shared Ubuntu/Colab host."""

    worker_id: int
    display_num: int
    sandbox_root: Path
    display_theme: DisplayThemeConfig
    desktop_state: DesktopStateConfig

    @property
    def display(self) -> str:
        return f":{self.display_num}"

    @property
    def home_dir(self) -> Path:
        return self.sandbox_root / "home"

    @property
    def config_dir(self) -> Path:
        return self.home_dir / ".config"

    @property
    def data_dir(self) -> Path:
        return self.home_dir / ".local" / "share"

    @property
    def tmp_dir(self) -> Path:
        return self.sandbox_root / "tmp"


def build_worker_env(spec: DesktopWorkerSpec, base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Construct isolated environment variables for one Xvfb desktop worker."""
    env = dict(base_env if base_env is not None else os.environ)
    dpi_scale = round(spec.display_theme.dpi / 96.0, 2)
    env.update(
        {
            "DISPLAY": spec.display,
            "HOME": str(spec.home_dir),
            "XDG_CONFIG_HOME": str(spec.config_dir),
            "XDG_DATA_HOME": str(spec.data_dir),
            "XDG_CACHE_HOME": str(spec.sandbox_root / "cache"),
            "TMPDIR": str(spec.tmp_dir),
            "GTK_THEME": spec.display_theme.gtk_theme,
            "GDK_SCALE": str(max(1, int(round(dpi_scale)))),
            "GDK_DPI_SCALE": str(spec.display_theme.font_scale),
            "QT_SCALE_FACTOR": str(dpi_scale),
            "PRISM_DISPLAY_CONFIG": spec.display_theme.config_id,
            "PRISM_DESKTOP_STATE": spec.desktop_state.state_id,
        }
    )
    return env


def render_gtk3_settings(theme: DisplayThemeConfig) -> str:
    """Render GTK3 settings.ini enforcing theme, dark preference, and font scale."""
    prefer_dark = "1" if theme.color_scheme.lower() == "dark" else "0"
    font_pt = max(8, int(round(10 * theme.font_scale)))
    return (
        "[Settings]\n"
        f"gtk-theme-name={theme.gtk_theme}\n"
        f"gtk-application-prefer-dark-theme={prefer_dark}\n"
        f"gtk-font-name=Sans {font_pt}\n"
        f"gtk-xft-dpi={theme.dpi * 1024}\n"
    )


def render_xresources(theme: DisplayThemeConfig) -> str:
    """Render .Xresources for Xft DPI scaling."""
    return (
        f"Xft.dpi: {theme.dpi}\n"
        "Xft.antialias: 1\n"
        "Xft.hinting: 1\n"
        "Xft.hintstyle: hintslight\n"
    )


def stage_worker_sandbox(
    spec: DesktopWorkerSpec,
    *,
    seed_dir: Path | None = None,
) -> float:
    """Perform deterministic <1s reset of a worker's sandbox directory.

    Clears any prior run state, writes GTK3/.Xresources theme files, and copies
    the profile's seed artifact directory (if provided) into the isolated home.
    Returns reset wall time in milliseconds.
    """
    t0 = time.perf_counter()
    if spec.sandbox_root.exists():
        shutil.rmtree(spec.sandbox_root)

    (spec.config_dir / "gtk-3.0").mkdir(parents=True, exist_ok=True)
    spec.data_dir.mkdir(parents=True, exist_ok=True)
    spec.tmp_dir.mkdir(parents=True, exist_ok=True)
    (spec.sandbox_root / "cache").mkdir(parents=True, exist_ok=True)

    (spec.config_dir / "gtk-3.0" / "settings.ini").write_text(
        render_gtk3_settings(spec.display_theme), encoding="utf-8"
    )
    (spec.home_dir / ".Xresources").write_text(
        render_xresources(spec.display_theme), encoding="utf-8"
    )

    if seed_dir is not None and seed_dir.exists():
        dest = spec.home_dir / "workspace"
        shutil.copytree(seed_dir, dest, dirs_exist_ok=True)

    return (time.perf_counter() - t0) * 1000.0


def resolve_browser_binary() -> str | None:
    """Locate a real non-snap Chromium/Chrome binary (prefers Playwright Chromium)."""
    search_roots = [
        Path.home() / ".cache" / "ms-playwright",
        Path("/root/.cache/ms-playwright"),
    ]
    for root in search_roots:
        if root.exists():
            for candidate in sorted(root.glob("chromium-*/chrome-linux*/chrome"), reverse=True):
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return str(candidate)
    for name in ("google-chrome", "google-chrome-stable", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return shutil.which("chromium-browser")


def build_xvfb_command(spec: DesktopWorkerSpec) -> list[str]:
    """Build the Xvfb command line for this worker's resolution and DPI."""
    screen = f"{spec.display_theme.width}x{spec.display_theme.height}x24"
    return [
        "Xvfb",
        spec.display,
        "-screen",
        "0",
        screen,
        "-dpi",
        str(spec.display_theme.dpi),
        "-nolisten",
        "tcp",
        "-ac",
    ]


def build_window_geometry_commands(spec: DesktopWorkerSpec) -> list[list[str]]:
    """Build wmctrl/xdotool commands to apply the initial DesktopStateConfig."""
    w = spec.display_theme.width
    h = spec.display_theme.height
    mode = spec.desktop_state.window_mode

    if mode == "maximized":
        return [["wmctrl", "-r", ":ACTIVE:", "-b", "add,maximized_vert,maximized_horz"]]
    if mode == "tiled_left":
        return [
            ["wmctrl", "-r", ":ACTIVE:", "-b", "remove,maximized_vert,maximized_horz"],
            ["wmctrl", "-r", ":ACTIVE:", "-e", f"0,0,0,{w // 2},{h}"],
        ]
    if mode == "tiled_right":
        return [
            ["wmctrl", "-r", ":ACTIVE:", "-b", "remove,maximized_vert,maximized_horz"],
            ["wmctrl", "-r", ":ACTIVE:", "-e", f"0,{w // 2},0,{w // 2},{h}"],
        ]
    if mode == "floating_center":
        fw = int(w * 0.72)
        fh = int(h * 0.75)
        fx = (w - fw) // 2
        fy = (h - fh) // 2
        return [
            ["wmctrl", "-r", ":ACTIVE:", "-b", "remove,maximized_vert,maximized_horz"],
            ["wmctrl", "-r", ":ACTIVE:", "-e", f"0,{fx},{fy},{fw},{fh}"],
        ]
    # floating_offset
    fw = int(w * 0.68)
    fh = int(h * 0.70)
    fx = spec.desktop_state.window_x or int(w * 0.12)
    fy = spec.desktop_state.window_y or int(h * 0.10)
    return [
        ["wmctrl", "-r", ":ACTIVE:", "-b", "remove,maximized_vert,maximized_horz"],
        ["wmctrl", "-r", ":ACTIVE:", "-e", f"0,{fx},{fy},{fw},{fh}"],
    ]


class XvfbDesktopSession:
    """Context-managed single isolated Xvfb + openbox desktop session."""

    def __init__(
        self,
        spec: DesktopWorkerSpec,
        *,
        seed_dir: Path | None = None,
    ) -> None:
        self.spec = spec
        self.seed_dir = seed_dir
        self._procs: list[subprocess.Popen[bytes]] = []
        self.env: dict[str, str] = {}
        self.last_reset_ms: float = 0.0

    def start(self, launch_cmd: Sequence[str] = ()) -> float:
        """Stage sandbox, boot Xvfb + openbox, and optionally launch target app."""
        self.last_reset_ms = stage_worker_sandbox(self.spec, seed_dir=self.seed_dir)
        self.env = build_worker_env(self.spec)

        xvfb_proc = subprocess.Popen(
            build_xvfb_command(self.spec),
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._procs.append(xvfb_proc)
        time.sleep(0.25)

        if shutil.which("xrdb"):
            subprocess.run(
                ["xrdb", "-merge", str(self.spec.home_dir / ".Xresources")],
                env=self.env,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        if shutil.which("openbox"):
            wm_proc = subprocess.Popen(
                ["openbox"],
                env=self.env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._procs.append(wm_proc)
            time.sleep(0.2)

        if launch_cmd:
            app_proc = subprocess.Popen(
                list(launch_cmd),
                env=self.env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._procs.append(app_proc)
            self.wait_for_visible_window(timeout_s=12.0)
            self.apply_desktop_state()

        return self.last_reset_ms

    def apply_desktop_state(self) -> None:
        """Apply DesktopStateConfig: background clutter first, then focus & tile target app."""
        # Spawn real background clutter windows BEFORE focusing the target app so they don't steal focus
        for bg_name in self.spec.desktop_state.background_windows:
            bg_bin = shutil.which("xterm") or shutil.which("xmessage")
            if bg_bin:
                cmd = (
                    [bg_bin, "-title", f"bg-{bg_name}", "-geometry", "60x18+40+40"]
                    if bg_bin.endswith("xterm")
                    else [bg_bin, "-title", f"bg-{bg_name}", f"Background: {bg_name}"]
                )
                self._procs.append(
                    subprocess.Popen(
                        cmd,
                        env=self.env,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                )
                time.sleep(0.2)
                if shutil.which("wmctrl"):
                    subprocess.run(
                        ["wmctrl", "-r", f"bg-{bg_name}", "-b", "add,below"],
                        env=self.env,
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )

        # Spawn a real visible notification banner overlay if configured
        if self.spec.desktop_state.notification_banner:
            msg_bin = shutil.which("xmessage")
            if msg_bin:
                self._procs.append(
                    subprocess.Popen(
                        [
                            msg_bin,
                            "-geometry",
                            f"+{max(0, self.spec.display_theme.width - 340)}+24",
                            "System update available — restart later",
                        ],
                        env=self.env,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                )
                time.sleep(0.15)

        if shutil.which("wmctrl"):
            for cmd in build_window_geometry_commands(self.spec):
                subprocess.run(
                    cmd,
                    env=self.env,
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            time.sleep(0.3)

    def wait_for_visible_window(self, *, timeout_s: float = 12.0, poll_s: float = 0.4) -> bool:
        """Poll X11 until at least one visible application window is mapped."""
        if not shutil.which("xdotool"):
            time.sleep(min(timeout_s, 1.0))
            return False
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            res = subprocess.run(
                ["xdotool", "search", "--onlyvisible", "--name", "."],
                env=self.env,
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                time.sleep(0.8)  # allow initial paint to complete
                return True
            time.sleep(poll_s)
        return False

    def capture_screenshot(self, output_path: Path) -> Path:
        """Capture the worker's virtual framebuffer to PNG via scrot or import."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if shutil.which("scrot"):
            subprocess.run(
                ["scrot", "-o", str(output_path)],
                env=self.env,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return output_path
        if shutil.which("import"):
            subprocess.run(
                ["import", "-window", "root", str(output_path)],
                env=self.env,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return output_path
        raise RuntimeError("Neither 'scrot' nor ImageMagick 'import' is installed")

    def stop(self) -> None:
        """Terminate all process groups in this worker slot cleanly."""
        import signal

        for proc in reversed(self._procs):
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except Exception:
                    proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except Exception:
                        proc.kill()
        self._procs.clear()
