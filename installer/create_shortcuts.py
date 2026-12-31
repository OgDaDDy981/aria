"""
Create or remove native Windows Desktop & Start Menu shortcuts for ARIA.

When a built bundle exists at dist/ARIA/ARIA.exe, shortcuts target that executable.
Otherwise they target .venv/Scripts/pythonw.exe running main.py with no console window.
Each shortcut is stamped with ARIA's explicit AppUserModelID so Windows groups it
properly with the running window and taskbar pins.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Iterable

APP_SHORTCUT_NAME = "ARIA.lnk"
APP_USER_MODEL_ID = "ARIA.LocalIntelligence.Desktop.7"
APP_DESCRIPTION = "ARIA — Local Autonomous Windows Intelligence"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ICON_PATH = PROJECT_ROOT / "web" / "aria_icon.ico"
DIST_EXE_PATH = PROJECT_ROOT / "dist" / "ARIA" / "ARIA.exe"


def _resolve_launch_spec(target_exe: Path | None = None) -> tuple[Path, str, Path]:
    """Return (executable, arguments, working_dir) for launching ARIA without a console."""
    if target_exe is not None:
        exe = target_exe.resolve()
        return exe, "", exe.parent

    if DIST_EXE_PATH.is_file():
        return DIST_EXE_PATH.resolve(), "", DIST_EXE_PATH.resolve().parent

    venv_pythonw = PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe"
    if venv_pythonw.is_file():
        main_py = PROJECT_ROOT / "main.py"
        return venv_pythonw.resolve(), f'"{main_py}"', PROJECT_ROOT

    cur_dir = Path(sys.executable).resolve().parent
    sibling_pythonw = cur_dir / "pythonw.exe"
    exe = sibling_pythonw if sibling_pythonw.is_file() else Path(sys.executable).resolve()
    main_py = PROJECT_ROOT / "main.py"
    return exe, f'"{main_py}"', PROJECT_ROOT


def _resolve_shortcut_dirs(desktop: bool, start_menu: bool) -> list[Path]:
    """Resolve user Desktop (including OneDrive redirection) and Start Menu Programs dirs."""
    dirs: list[Path] = []
    if os.name == "nt":
        try:
            import win32com.client

            shell = win32com.client.Dispatch("WScript.Shell")
            if desktop:
                dirs.append(Path(shell.SpecialFolders("Desktop")))
            if start_menu:
                dirs.append(Path(shell.SpecialFolders("Programs")))
            return dirs
        except Exception:
            pass
    if desktop:
        dirs.append(Path.home() / "Desktop")
    if start_menu:
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        dirs.append(Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return dirs


def _stamp_app_user_model_id(lnk_path: Path, app_id: str) -> bool:
    """Write System.AppUserModel.ID onto a .lnk file so Windows taskbar pinning groups cleanly."""
    try:
        from win32com.propsys import propsys, pscon

        # GPS_READWRITE = 2
        store = propsys.SHGetPropertyStoreFromParsingName(str(lnk_path), None, 2, propsys.IID_IPropertyStore)
        store.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType(app_id))
        store.Commit()
        return True
    except Exception:
        return False


def create_shortcut(
    lnk_path: Path,
    *,
    executable: Path,
    arguments: str,
    working_dir: Path,
    icon_path: Path | None = None,
    description: str = APP_DESCRIPTION,
    app_id: str = APP_USER_MODEL_ID,
) -> tuple[Path, bool]:
    """Create or update a single Windows .lnk shortcut and stamp its AppUserModelID."""
    import win32com.client

    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    shell = win32com.client.Dispatch("WScript.Shell")
    shortcut = shell.CreateShortCut(str(lnk_path))
    shortcut.TargetPath = str(executable)
    shortcut.Arguments = arguments
    shortcut.WorkingDirectory = str(working_dir)
    shortcut.Description = description
    shortcut.WindowStyle = 1  # SW_SHOWNORMAL
    if icon_path is not None and icon_path.is_file():
        shortcut.IconLocation = f"{icon_path},0"
    shortcut.save()
    stamped = _stamp_app_user_model_id(lnk_path, app_id)
    return lnk_path, stamped


def install_shortcuts(
    target_dirs: Iterable[Path],
    *,
    target_exe: Path | None = None,
    icon_path: Path | None = DEFAULT_ICON_PATH,
) -> list[tuple[Path, bool]]:
    executable, arguments, working_dir = _resolve_launch_spec(target_exe)
    results: list[tuple[Path, bool]] = []
    for folder in target_dirs:
        lnk_path = folder / APP_SHORTCUT_NAME
        results.append(
            create_shortcut(
                lnk_path,
                executable=executable,
                arguments=arguments,
                working_dir=working_dir,
                icon_path=icon_path,
            )
        )
    return results


def remove_shortcuts(target_dirs: Iterable[Path]) -> list[Path]:
    removed: list[Path] = []
    for folder in target_dirs:
        lnk_path = folder / APP_SHORTCUT_NAME
        if lnk_path.is_file():
            lnk_path.unlink()
            removed.append(lnk_path)
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="Create or remove ARIA Windows app shortcuts.")
    parser.add_argument("--desktop-only", action="store_true", help="Only manage the Desktop shortcut")
    parser.add_argument("--start-menu-only", action="store_true", help="Only manage the Start Menu shortcut")
    parser.add_argument("--remove", action="store_true", help="Remove existing ARIA shortcuts")
    parser.add_argument("--target-exe", type=Path, default=None, help="Override launch executable path")
    args = parser.parse_args()

    if os.name != "nt":
        print("Windows shortcuts are only supported on Windows.", file=sys.stderr)
        return 1

    desktop = not args.start_menu_only
    start_menu = not args.desktop_only
    target_dirs = _resolve_shortcut_dirs(desktop=desktop, start_menu=start_menu)

    if args.remove:
        removed = remove_shortcuts(target_dirs)
        if not removed:
            print("No ARIA shortcuts found to remove.")
        for p in removed:
            print(f"REMOVED: {p}")
        return 0

    executable, arguments, _ = _resolve_launch_spec(args.target_exe)
    print(f"Launch target: {executable} {arguments}".rstrip())
    if DEFAULT_ICON_PATH.is_file():
        print(f"Icon: {DEFAULT_ICON_PATH}")
    results = install_shortcuts(target_dirs, target_exe=args.target_exe)
    for path, stamped in results:
        tag = "AppID=OK" if stamped else "AppID=skipped"
        print(f"CREATED: {path} ({tag})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
