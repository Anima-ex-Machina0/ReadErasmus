"""Windows shell, file association, shortcut, and per-user uninstall registry integration (stdlib-only)."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
from pathlib import Path

from app.i18n import N_, tr

if os.name == "nt":
    import winreg
else:  # pragma: no cover - Windows target module
    winreg = None  # type: ignore[assignment]

APP_DISPLAY_NAME = "ReadErasmus"
APP_DESCRIPTION = N_("Чтение, оцифровка OCR, разметка и библиотека книг (PDF, DJVU, FB2, EPUB, DOCX, CBZ)")
APP_REG_KEY = "ReadErasmus"
PROGID_PREFIX = "ReadErasmus"

ASSOCIATION_GROUPS: list[tuple[str, str, list[str]]] = [
    ("PDF", N_("Документы PDF (.pdf)"), [".pdf"]),
    ("DJVU", N_("Документы DJVU (.djvu, .djv)"), [".djvu", ".djv"]),
    ("EBOOKS", N_("Электронные книги (.fb2, .epub, .mobi, .azw, .azw3)"), [".fb2", ".epub", ".mobi", ".azw", ".azw3"]),
    ("OFFICE", N_("Текстовые документы (.docx, .rtf, .txt)"), [".docx", ".rtf", ".txt"]),
    ("COMICS", N_("Комиксы и архивы (.cbz, .cbr)"), [".cbz", ".cbr"]),
    ("XPS", N_("Документы XPS (.xps, .oxps)"), [".xps", ".oxps"]),
]

EXTENSION_DESCRIPTIONS: dict[str, str] = {
    ".pdf": N_("Документ PDF (ReadErasmus)"),
    ".djvu": N_("Документ DJVU (ReadErasmus)"),
    ".djv": N_("Документ DJVU (ReadErasmus)"),
    ".fb2": N_("Книга FictionBook FB2 (ReadErasmus)"),
    ".epub": N_("Электронная книга EPUB (ReadErasmus)"),
    ".mobi": N_("Электронная книга MOBI (ReadErasmus)"),
    ".azw": N_("Электронная книга AZW (ReadErasmus)"),
    ".azw3": N_("Электронная книга AZW3 (ReadErasmus)"),
    ".docx": N_("Документ Word DOCX (ReadErasmus)"),
    ".rtf": N_("Документ RTF (ReadErasmus)"),
    ".txt": N_("Текстовый документ TXT (ReadErasmus)"),
    ".cbz": N_("Комикс CBZ (ReadErasmus)"),
    ".cbr": N_("Комикс CBR (ReadErasmus)"),
    ".xps": N_("Документ XPS (ReadErasmus)"),
    ".oxps": N_("Документ OpenXPS (ReadErasmus)"),
}

ALL_ASSOCIATED_EXTENSIONS: tuple[str, ...] = tuple(EXTENSION_DESCRIPTIONS.keys())


def get_app_description() -> str:
    return tr(APP_DESCRIPTION)


def get_association_groups() -> list[tuple[str, str, list[str]]]:
    return [(gid, tr(lbl), list(exts)) for gid, lbl, exts in ASSOCIATION_GROUPS]


def get_extension_description(ext: str) -> str:
    norm = _normalize_ext(ext)
    raw = EXTENSION_DESCRIPTIONS.get(norm)
    if raw:
        return tr(raw)
    return tr("Документ {ext} ({app})", ext=norm.upper().lstrip("."), app=APP_DISPLAY_NAME)


def _normalize_ext(ext: str) -> str:
    s = ext.strip().lower()
    if not s.startswith("."):
        s = "." + s
    return s


def _prog_id_for_ext(ext: str) -> str:
    clean = _normalize_ext(ext).lstrip(".")
    return f"{PROGID_PREFIX}.{clean}"


def notify_shell_associations_changed() -> None:
    """Notify Windows Explorer to refresh file icons and default handlers immediately."""
    if os.name != "nt":
        return
    try:
        # SHCNE_ASSOCCHANGED = 0x08000000, SHCNF_IDLIST = 0x0000
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
    except Exception:
        pass


def resolve_current_launch_command() -> tuple[Path, str]:
    """Return (executable_path, shell_open_command) for the currently running app."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return exe, f'"{exe}" "%1"'

    py_exe = Path(sys.executable).resolve()
    pyw = py_exe.with_name("pythonw.exe")
    launcher = pyw if pyw.is_file() else py_exe
    main_py = Path(__file__).resolve().parent.parent / "main.py"
    return launcher, f'"{launcher}" "{main_py}" "%1"'


def _delete_tree_hkcu(subkey: str) -> None:
    if winreg is None:
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_ALL_ACCESS) as key:
            sub_names: list[str] = []
            idx = 0
            while True:
                try:
                    sub_names.append(winreg.EnumKey(key, idx))
                    idx += 1
                except OSError:
                    break
        for child in sub_names:
            _delete_tree_hkcu(f"{subkey}\\{child}")
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, subkey)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def _read_reg_default(root_key, subkey: str, value_name: str | None = None) -> str:
    if winreg is None:
        return ""
    try:
        with winreg.OpenKey(root_key, subkey, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, value_name)
            return str(val or "")
    except OSError:
        return ""


def _get_windows_user_choice_progid(ext: str) -> str:
    return _read_reg_default(
        winreg.HKEY_CURRENT_USER,
        f"Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\FileExts\\{ext}\\UserChoice",
        "ProgId",
    )


def _set_hkcu_str(subkey: str, name: str | None, value: str) -> None:
    assert winreg is not None
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)


def _set_hkcu_dword(subkey: str, name: str, value: int) -> None:
    assert winreg is not None
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, int(value))


def register_file_associations(
    exe_path: Path,
    extensions: list[str] | tuple[str, ...] | None = None,
    icon_path: Path | None = None,
    launch_command: str | None = None,
    reg_base: str = "Software",
    notify_shell: bool = True,
) -> dict:
    """
    Register ReadErasmus under HKCU\\{reg_base} with ProgIDs, OpenWithProgids,
    Capabilities, RegisteredApplications, and direct Classes defaults where unclaimed.
    """
    if winreg is None:
        return {"registered": 0, "immediate_defaults": [], "needs_windows_confirm": []}

    exe = Path(exe_path).resolve()
    cmd = launch_command or f'"{exe}" "%1"'
    icon_target = Path(icon_path).resolve() if (icon_path and Path(icon_path).exists()) else exe
    icon_val = f"{icon_target},0"
    exts = [_normalize_ext(e) for e in (extensions if extensions is not None else ALL_ASSOCIATED_EXTENSIONS)]
    exts = list(dict.fromkeys(e for e in exts if e))

    # 1. Applications\<exe.name>
    app_key = f"{reg_base}\\Classes\\Applications\\{exe.name}"
    _set_hkcu_str(app_key, "FriendlyAppName", APP_DISPLAY_NAME)
    _set_hkcu_str(f"{app_key}\\DefaultIcon", None, icon_val)
    _set_hkcu_str(f"{app_key}\\shell\\open\\command", None, cmd)

    cap_key = f"{reg_base}\\{APP_REG_KEY}\\Capabilities"
    _set_hkcu_str(cap_key, "ApplicationName", APP_DISPLAY_NAME)
    _set_hkcu_str(cap_key, "ApplicationDescription", get_app_description())
    _set_hkcu_str(cap_key, "ApplicationIcon", icon_val)

    immediate_defaults: list[str] = []
    needs_confirm: list[str] = []

    for ext in exts:
        prog_id = _prog_id_for_ext(ext)
        desc = get_extension_description(ext)

        # 2a. ProgID key
        pid_key = f"{reg_base}\\Classes\\{prog_id}"
        _set_hkcu_str(pid_key, None, desc)
        _set_hkcu_str(f"{pid_key}\\DefaultIcon", None, icon_val)
        _set_hkcu_str(f"{pid_key}\\shell\\open", "FriendlyAppName", APP_DISPLAY_NAME)
        _set_hkcu_str(f"{pid_key}\\shell\\open\\command", None, cmd)

        # 2b. OpenWithProgids & SupportedTypes
        _set_hkcu_str(f"{reg_base}\\Classes\\{ext}\\OpenWithProgids", prog_id, "")
        _set_hkcu_str(f"{app_key}\\SupportedTypes", ext, "")

        # 2c. Capabilities\FileAssociations
        _set_hkcu_str(f"{cap_key}\\FileAssociations", ext, prog_id)

        # 2d. Direct extension default when not already claimed by Windows UserChoice
        user_choice = _get_windows_user_choice_progid(ext) if reg_base.lower() == "software" else ""
        if not user_choice:
            _set_hkcu_str(f"{reg_base}\\Classes\\{ext}", None, prog_id)
            immediate_defaults.append(ext)
        elif user_choice == prog_id:
            immediate_defaults.append(ext)
        else:
            needs_confirm.append(ext)

    # 3. RegisteredApplications
    _set_hkcu_str(f"{reg_base}\\RegisteredApplications", APP_DISPLAY_NAME, cap_key)

    if notify_shell:
        notify_shell_associations_changed()

    return {
        "registered": len(exts),
        "immediate_defaults": immediate_defaults,
        "needs_windows_confirm": needs_confirm,
    }


def unregister_file_associations(reg_base: str = "Software", notify_shell: bool = True) -> None:
    """Remove ReadErasmus file associations, ProgIDs, and RegisteredApplications from HKCU."""
    if winreg is None:
        return

    # Remove RegisteredApplications entry
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{reg_base}\\RegisteredApplications", 0, winreg.KEY_ALL_ACCESS) as k:
            winreg.DeleteValue(k, APP_DISPLAY_NAME)
    except OSError:
        pass

    # Remove Capabilities subtree
    _delete_tree_hkcu(f"{reg_base}\\{APP_REG_KEY}\\Capabilities")
    # Remove parent app key if empty
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, f"{reg_base}\\{APP_REG_KEY}")
    except OSError:
        pass

    # Clean Applications\ReadErasmus.exe
    _delete_tree_hkcu(f"{reg_base}\\Classes\\Applications\\ReadErasmus.exe")

    for ext in ALL_ASSOCIATED_EXTENSIONS:
        prog_id = _prog_id_for_ext(ext)
        _delete_tree_hkcu(f"{reg_base}\\Classes\\{prog_id}")

        # Remove OpenWithProgids value
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, f"{reg_base}\\Classes\\{ext}\\OpenWithProgids", 0, winreg.KEY_ALL_ACCESS
            ) as k:
                winreg.DeleteValue(k, prog_id)
        except OSError:
            pass

        # Clear default value only if it belongs to ReadErasmus
        cur_def = _read_reg_default(winreg.HKEY_CURRENT_USER, f"{reg_base}\\Classes\\{ext}", None)
        if cur_def.startswith(f"{PROGID_PREFIX}."):
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, f"{reg_base}\\Classes\\{ext}", 0, winreg.KEY_ALL_ACCESS
                ) as k:
                    winreg.DeleteValue(k, None)
            except OSError:
                pass

    if notify_shell:
        notify_shell_associations_changed()


def get_association_status(
    extensions: list[str] | tuple[str, ...] | None = None,
    reg_base: str = "Software",
) -> dict[str, dict]:
    """Inspect registration and default handler status for each extension."""
    exts = [_normalize_ext(e) for e in (extensions if extensions is not None else ALL_ASSOCIATED_EXTENSIONS)]
    result: dict[str, dict] = {}
    if winreg is None:
        return {e: {"registered": False, "is_default": False, "current_progid": ""} for e in exts}

    cap_fa_key = f"{reg_base}\\{APP_REG_KEY}\\Capabilities\\FileAssociations"
    for ext in exts:
        prog_id = _prog_id_for_ext(ext)
        cap_val = _read_reg_default(winreg.HKEY_CURRENT_USER, cap_fa_key, ext)
        pid_cmd = _read_reg_default(winreg.HKEY_CURRENT_USER, f"{reg_base}\\Classes\\{prog_id}\\shell\\open\\command", None)
        registered = (cap_val == prog_id) and bool(pid_cmd)

        user_choice = _get_windows_user_choice_progid(ext) if reg_base.lower() == "software" else ""
        class_def = _read_reg_default(winreg.HKEY_CURRENT_USER, f"{reg_base}\\Classes\\{ext}", None)
        if user_choice:
            current_progid = user_choice
        elif class_def:
            current_progid = class_def
        else:
            # Also inspect HKCR only when operating on real Software hive
            hkcr_def = _read_reg_default(winreg.HKEY_CLASSES_ROOT, ext, None) if reg_base.lower() == "software" else ""
            current_progid = hkcr_def

        is_default = (current_progid == prog_id)
        result[ext] = {
            "registered": registered,
            "is_default": is_default,
            "current_progid": current_progid,
        }
    return result


def open_windows_default_apps_settings() -> None:
    """Open Windows Default Apps settings directly to ReadErasmus (fallback to general page)."""
    if os.name != "nt":
        return
    try:
        os.startfile("ms-settings:defaultapps?registeredAppUser=ReadErasmus")
    except Exception:
        try:
            os.startfile("ms-settings:defaultapps")
        except Exception:
            pass


def get_desktop_dir() -> Path:
    """Resolve user's Desktop folder (supporting OneDrive / localized Windows folders)."""
    if os.name == "nt":
        try:
            buf = ctypes.create_unicode_buffer(1024)
            # CSIDL_DESKTOPDIRECTORY = 0x0010
            if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
                return Path(buf.value)
        except Exception:
            pass
    return Path.home() / "Desktop"


def get_start_menu_programs_dir() -> Path:
    """Resolve current user's Start Menu Programs folder."""
    if os.name == "nt":
        try:
            buf = ctypes.create_unicode_buffer(1024)
            # CSIDL_PROGRAMS = 0x0002
            if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0002, None, 0, buf) == 0 and buf.value:
                return Path(buf.value)
        except Exception:
            pass
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def create_windows_shortcut(
    lnk_path: Path,
    target_exe: Path,
    arguments: str = "",
    working_dir: Path | None = None,
    icon_path: Path | None = None,
    description: str = "",
) -> None:
    """Create a Windows .lnk shortcut using WScript.Shell without showing a console window."""
    if os.name != "nt":
        return

    lnk = Path(lnk_path).resolve()
    lnk.parent.mkdir(parents=True, exist_ok=True)
    target = Path(target_exe).resolve()
    wdir = Path(working_dir).resolve() if working_dir else target.parent
    ico = Path(icon_path).resolve() if (icon_path and Path(icon_path).exists()) else target

    def ps_sq(s: str) -> str:
        return "'" + s.replace("'", "''") + "'"

    lines = [
        "$sh = New-Object -ComObject WScript.Shell",
        f"$sc = $sh.CreateShortcut({ps_sq(str(lnk))})",
        f"$sc.TargetPath = {ps_sq(str(target))}",
        f"$sc.WorkingDirectory = {ps_sq(str(wdir))}",
        f"$sc.IconLocation = {ps_sq(str(ico) + ',0')}",
    ]
    if arguments:
        lines.append(f"$sc.Arguments = {ps_sq(arguments)}")
    if description:
        lines.append(f"$sc.Description = {ps_sq(description)}")
    lines.append("$sc.Save()")

    kwargs: dict = {"capture_output": True, "timeout": 15}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    res = subprocess.run(["powershell", "-NoProfile", "-Command", "; ".join(lines)], **kwargs)
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="ignore").strip()
        raise RuntimeError(tr("Не удалось создать ярлык {path}: {err}", path=lnk, err=err))


def register_uninstall_entry(
    install_dir: Path,
    exe_path: Path,
    version: str,
    icon_path: Path | None = None,
    reg_base: str = "Software",
) -> None:
    """Register per-user Add/Remove Programs uninstall entry in HKCU."""
    if winreg is None:
        return

    idir = Path(install_dir).resolve()
    exe = Path(exe_path).resolve()
    ico = Path(icon_path).resolve() if (icon_path and Path(icon_path).exists()) else exe

    # Calculate installed size in KB
    total_bytes = 0
    try:
        for p in idir.rglob("*"):
            if p.is_file():
                total_bytes += p.stat().st_size
    except OSError:
        pass
    size_kb = max(1024, int(total_bytes // 1024))

    ukey = f"{reg_base}\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{APP_REG_KEY}"
    _set_hkcu_str(ukey, "DisplayName", APP_DISPLAY_NAME)
    _set_hkcu_str(ukey, "DisplayVersion", version)
    _set_hkcu_str(ukey, "Publisher", APP_DISPLAY_NAME)
    _set_hkcu_str(ukey, "InstallLocation", str(idir))
    _set_hkcu_str(ukey, "DisplayIcon", f"{ico},0")
    _set_hkcu_str(ukey, "UninstallString", f'"{exe}" --uninstall')
    _set_hkcu_str(ukey, "QuietUninstallString", f'"{exe}" --uninstall')
    _set_hkcu_dword(ukey, "NoModify", 1)
    _set_hkcu_dword(ukey, "NoRepair", 1)
    _set_hkcu_dword(ukey, "EstimatedSize", size_kb)


def unregister_uninstall_entry(reg_base: str = "Software") -> None:
    """Remove per-user Add/Remove Programs entry from HKCU."""
    if winreg is None:
        return
    _delete_tree_hkcu(f"{reg_base}\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{APP_REG_KEY}")


def is_user_admin() -> bool:
    """Return True if current Windows process runs with Administrator privileges."""
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def can_write_directory(path: Path) -> bool:
    """Check whether current process can create files inside path (or its nearest existing ancestor)."""
    probe_dir = Path(path).resolve()
    while not probe_dir.exists():
        parent = probe_dir.parent
        if parent == probe_dir:
            return False
        probe_dir = parent
    if not probe_dir.is_dir():
        return False
    probe_file = probe_dir / f".readerasmus_write_probe_{os.getpid()}"
    try:
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink(missing_ok=True)
        return True
    except OSError:
        try:
            probe_file.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def relaunch_elevated(exe_path: Path, args: list[str]) -> bool:
    """Re-launch executable with UAC elevation ('runas'). Returns True if ShellExecuteW succeeded."""
    if os.name != "nt":
        return False
    exe = Path(exe_path).resolve()
    params = subprocess.list2cmdline([str(a) for a in args])
    try:
        res = int(
            ctypes.windll.shell32.ShellExecuteW(
                None,
                "runas",
                str(exe),
                params,
                str(exe.parent),
                1,
            )
        )
        return res > 32
    except Exception:
        return False


def launch_unelevated(exe_path: Path) -> None:
    """Start executable as normal user when running elevated so Drag & Drop from Explorer keeps working."""
    exe = Path(exe_path).resolve()
    if not exe.is_file():
        return
    try:
        if os.name == "nt" and is_user_admin():
            subprocess.Popen(["explorer.exe", str(exe)])
        else:
            subprocess.Popen([str(exe)], cwd=str(exe.parent))
    except Exception:
        pass


def cleanup_legacy_readera_studio_install(
    remove_install_dirs: bool = True,
    reg_base: str = "Software",
    notify_shell: bool = True,
) -> dict:
    """Remove leftover ReadEra Studio / ReadEra Desktop registry keys, shortcuts, and old install folders."""
    shortcuts_removed: list[str] = []
    dirs_removed: list[str] = []

    if winreg is not None:
        # 1. Remove legacy RegisteredApplications entries
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, f"{reg_base}\\RegisteredApplications", 0, winreg.KEY_ALL_ACCESS
            ) as k:
                for legacy_name in ("ReadEra Studio", "ReadEra Desktop"):
                    try:
                        winreg.DeleteValue(k, legacy_name)
                    except OSError:
                        pass
        except OSError:
            pass

        # 2. Remove legacy Capabilities & parent keys
        for legacy_key in ("ReadEraStudio", "ReadEraDesktop"):
            _delete_tree_hkcu(f"{reg_base}\\{legacy_key}\\Capabilities")
            _delete_tree_hkcu(f"{reg_base}\\{legacy_key}")

        # 3. Remove legacy Applications & Uninstall entries
        _delete_tree_hkcu(f"{reg_base}\\Classes\\Applications\\ReadEraStudio.exe")
        _delete_tree_hkcu(f"{reg_base}\\Classes\\Applications\\ReadEraDesktop.exe")
        _delete_tree_hkcu(f"{reg_base}\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\ReadEraStudio")

        # 4. Remove legacy ProgIDs & OpenWithProgids values
        for ext in ALL_ASSOCIATED_EXTENSIONS:
            clean_ext = _normalize_ext(ext).lstrip(".")
            legacy_pid = f"ReadEraStudio.{clean_ext}"
            _delete_tree_hkcu(f"{reg_base}\\Classes\\{legacy_pid}")
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, f"{reg_base}\\Classes\\{ext}\\OpenWithProgids", 0, winreg.KEY_ALL_ACCESS
                ) as k:
                    winreg.DeleteValue(k, legacy_pid)
            except OSError:
                pass
            cur_def = _read_reg_default(winreg.HKEY_CURRENT_USER, f"{reg_base}\\Classes\\{ext}", None)
            if cur_def.startswith("ReadEraStudio."):
                try:
                    with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER, f"{reg_base}\\Classes\\{ext}", 0, winreg.KEY_ALL_ACCESS
                    ) as k:
                        winreg.DeleteValue(k, None)
                except OSError:
                    pass

    if reg_base.lower() == "software":
        # 5. Remove legacy Desktop shortcuts
        desk = get_desktop_dir()
        for lnk_name in ("ReadEra Studio.lnk", "ReadEra Desktop.lnk"):
            p = desk / lnk_name
            try:
                if p.exists():
                    p.unlink(missing_ok=True)
                    shortcuts_removed.append(str(p))
            except OSError:
                pass

        # 6. Remove legacy Start Menu folder and loose shortcuts
        sm_roots = [get_start_menu_programs_dir()]
        prog_data = os.environ.get("PROGRAMDATA")
        if prog_data:
            sm_roots.append(Path(prog_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs")

        for sm_root in sm_roots:
            legacy_sm_dir = sm_root / "ReadEra Studio"
            try:
                if legacy_sm_dir.is_dir():
                    shutil.rmtree(legacy_sm_dir, ignore_errors=True)
                    if not legacy_sm_dir.exists():
                        dirs_removed.append(str(legacy_sm_dir))
            except OSError:
                pass
            for lnk_name in ("ReadEra Studio.lnk", "Удалить ReadEra Studio.lnk", "ReadEra Desktop.lnk"):
                p = sm_root / lnk_name
                try:
                    if p.exists():
                        p.unlink(missing_ok=True)
                        shortcuts_removed.append(str(p))
                except OSError:
                    pass

        # 7. Remove legacy installation directories if present and writable
        if remove_install_dirs:
            legacy_dirs: list[Path] = []
            seen_dirs: set[str] = set()
            for env_var in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
                base = os.environ.get(env_var)
                if base:
                    cand = Path(base) / "ReadEra Studio"
                    key = os.path.normcase(str(cand))
                    if key not in seen_dirs:
                        seen_dirs.add(key)
                        legacy_dirs.append(cand)
            local_app = os.environ.get("LOCALAPPDATA")
            if local_app:
                legacy_dirs.append(Path(local_app) / "Programs" / "ReadEra Studio")

            for d in legacy_dirs:
                try:
                    if d.is_dir() and can_write_directory(d):
                        shutil.rmtree(d, ignore_errors=True)
                        if not d.exists():
                            dirs_removed.append(str(d))
                except OSError:
                    pass

    if notify_shell:
        notify_shell_associations_changed()

    return {"shortcuts_removed": shortcuts_removed, "dirs_removed": dirs_removed}
