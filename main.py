# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Anima ex Machina
"""Entry point for ReadErasmus with single-instance IPC, Windows integration, self-test, and uninstaller."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from app.arch import get_process_arch
from app.qt_compat import QT_BACKEND, configure_high_dpi
from app.qt_compat.QtCore import Qt
from app.qt_compat.QtGui import QIcon
from app.qt_compat.QtNetwork import QLocalServer, QLocalSocket
from app.qt_compat.QtWidgets import QApplication, QCheckBox, QMessageBox

from app.config import (
    APP_EXEC_DIR,
    APP_NAME,
    APP_ORG,
    APP_USER_MODEL_ID,
    DATA_DIR,
    DB_PATH,
    IS_FROZEN,
    IS_PORTABLE,
    ensure_dirs,
    get_app_icon_path,
)
from app.i18n import (
    N_,
    SUPPORTED_LANGUAGES,
    detect_uninstaller_language,
    get_language,
    init_app_language,
    load_catalog,
    set_language,
    tr,
)
from app.ui.i18n_qt import apply_qt_locale

_IPC_SERVER_NAME = "ReadErasmus_SingleInstance_v1"


def _set_windows_app_id() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _run_self_test(out_path: str = "") -> int:
    """Verify bundled PyMuPDF, DjVuLibre, tessdata, QtSvg, QtNetwork, smart OCR/TOC, and paths."""
    report: dict = {
        "app_name": APP_NAME,
        "arch": get_process_arch(),
        "qt_backend": QT_BACKEND,
        "is_frozen": IS_FROZEN,
        "is_portable": IS_PORTABLE,
        "exec_dir": str(APP_EXEC_DIR),
        "data_dir": str(DATA_DIR),
        "pymupdf_ok": False,
        "qt_svg_ok": False,
        "qt_network_ok": False,
        "djvu_loaded": False,
        "tessdata_ok": False,
        "smart_ocr_ok": False,
        "smart_toc_ok": False,
        "windows_integration_ok": False,
        "i18n_ok": False,
        "error": "",
    }
    try:
        import pymupdf

        report["pymupdf_ok"] = bool(pymupdf.__doc__ is not None or pymupdf.version)

        from app.qt_compat import QtNetwork, QtSvg  # noqa: F401

        report["qt_svg_ok"] = True
        report["qt_network_ok"] = True

        from app.engine.djvu_engine import get_bundled_djvu_dir, load_djvulibre

        dj_dir = get_bundled_djvu_dir()
        report["djvu_dir"] = str(dj_dir)
        lib = load_djvulibre()
        report["djvu_loaded"] = lib is not None

        from app.editor.ocr_engine import get_bundled_tessdata_dir

        tess_dir = get_bundled_tessdata_dir()
        report["tessdata_dir"] = str(tess_dir)
        report["tessdata_ok"] = (tess_dir / "rus.traineddata").is_file() and (tess_dir / "eng.traineddata").is_file()

        import app.editor.smart_ocr as _so  # noqa: F401
        import app.editor.smart_toc as _st  # noqa: F401
        import app.windows_integration as _wi  # noqa: F401

        report["smart_ocr_ok"] = hasattr(_so, "smart_clean_ocr_words")
        report["smart_toc_ok"] = hasattr(_st, "generate_smart_toc")
        report["windows_integration_ok"] = hasattr(_wi, "register_file_associations")

        prev_lang = get_language()
        try:
            catalogs_ok = all(bool(load_catalog(lang.code)) for lang in SUPPORTED_LANGUAGES if lang.code != "ru")
            sample_ok = True
            lib_key = N_("Библиотека")
            for test_code in ("en", "zh", "ar"):
                set_language(test_code, exec_dir=APP_EXEC_DIR)
                if tr(lib_key) == lib_key:
                    sample_ok = False
                    break
            report["i18n_ok"] = catalogs_ok and sample_ok
        finally:
            set_language(prev_lang, exec_dir=APP_EXEC_DIR)

        exit_code = 0 if (
            report["pymupdf_ok"]
            and report["qt_svg_ok"]
            and report["qt_network_ok"]
            and report["djvu_loaded"]
            and report["tessdata_ok"]
            and report["smart_ocr_ok"]
            and report["smart_toc_ok"]
            and report["windows_integration_ok"]
            and report["i18n_ok"]
        ) else 1
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        exit_code = 1

    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if out_path:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(payload, encoding="utf-8")
    else:
        print(payload)
    return exit_code


def _run_uninstaller() -> int:
    """Interactive per-user Windows uninstaller invoked via --uninstall."""
    from app.windows_integration import (
        can_write_directory,
        cleanup_legacy_readera_studio_install,
        get_desktop_dir,
        get_start_menu_programs_dir,
        is_user_admin,
        relaunch_elevated,
        unregister_file_associations,
        unregister_uninstall_entry,
    )

    if IS_FROZEN and not can_write_directory(APP_EXEC_DIR) and not is_user_admin():
        if relaunch_elevated(Path(sys.executable).resolve(), ["--uninstall"]):
            return 0

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    init_app_language(detect_uninstaller_language(DB_PATH, APP_EXEC_DIR), exec_dir=APP_EXEC_DIR)
    apply_qt_locale(app)
    icon_p = get_app_icon_path()
    if icon_p.exists():
        app.setWindowIcon(QIcon(str(icon_p)))

    msg = QMessageBox()
    msg.setWindowTitle(tr("Удаление {app}", app=APP_NAME))
    msg.setIcon(QMessageBox.Icon.Question)
    msg.setText(tr("Удалить {app} с этого компьютера?", app=APP_NAME))
    msg.setInformativeText(
        tr(
            "Будут удалены ярлыки, ассоциации файлов Windows и папка программы.\nПуть установки: {path}",
            path=APP_EXEC_DIR,
        )
    )
    chk_data = QCheckBox(tr("Также удалить базу библиотеки, закладки и настройки ({path})", path=DATA_DIR))
    chk_data.setChecked(False)
    msg.setCheckBox(chk_data)
    btn_yes = msg.addButton(tr("Удалить"), QMessageBox.ButtonRole.AcceptRole)
    msg.addButton(tr("Отмена"), QMessageBox.ButtonRole.RejectRole)
    msg.exec()

    if msg.clickedButton() != btn_yes:
        return 0

    try:
        unregister_file_associations(notify_shell=True)
        unregister_uninstall_entry()
        cleanup_legacy_readera_studio_install(remove_install_dirs=True, notify_shell=False)
    except Exception:
        pass

    # Remove all shortcuts and Start Menu folder cleanly (including Удалить ReadErasmus.lnk)
    desktop_lnk = get_desktop_dir() / f"{APP_NAME}.lnk"
    sm_root = get_start_menu_programs_dir()
    start_dir = sm_root / APP_NAME
    candidates: list[Path] = [
        desktop_lnk,
        sm_root / f"{APP_NAME}.lnk",
        sm_root / f"Удалить {APP_NAME}.lnk",
        sm_root / f"{tr('Удалить')} {APP_NAME}.lnk",
        start_dir / f"{APP_NAME}.lnk",
        start_dir / f"Удалить {APP_NAME}.lnk",
        start_dir / f"{tr('Удалить')} {APP_NAME}.lnk",
    ]
    try:
        candidates.extend(sm_root.glob(f"*{APP_NAME}*.lnk"))
    except OSError:
        pass
    for candidate in candidates:
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        if start_dir.is_dir():
            shutil.rmtree(start_dir, ignore_errors=True)
    except OSError:
        pass

    if chk_data.isChecked() and DATA_DIR.exists():
        try:
            shutil.rmtree(DATA_DIR, ignore_errors=True)
        except OSError:
            pass

    # Show completion dialog BEFORE spawning folder self-deletion so handles can release on exit
    QMessageBox.information(
        None,
        APP_NAME,
        tr("{app} удалён. Ассоциации файлов и ярлыки очищены.", app=APP_NAME),
    )

    if IS_FROZEN:
        # Leave APP_EXEC_DIR before spawning detached retry cleanup so directory handle isn't locked
        tmp_dir = tempfile.gettempdir()
        try:
            os.chdir(tmp_dir)
        except OSError:
            pass
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        cmd_str = (
            f'for /L %i in (1,1,20) do ('
            f'ping -n 2 127.0.0.1 >nul & '
            f'rmdir /s /q "{APP_EXEC_DIR}" 2>nul & '
            f'if not exist "{APP_EXEC_DIR}" exit /b 0)'
        )
        try:
            subprocess.Popen(
                ["cmd.exe", "/c", cmd_str],
                cwd=tmp_dir,
                close_fds=True,
                creationflags=flags,
            )
        except Exception:
            pass

    return 0


def _try_forward_to_running_instance(initial_files: list[str]) -> bool:
    """If another ReadErasmus instance is listening on IPC, forward files and return True."""
    sock = QLocalSocket()
    sock.connectToServer(_IPC_SERVER_NAME)
    if not sock.waitForConnected(350):
        return False
    payload = (json.dumps({"files": initial_files}, ensure_ascii=False) + "\n").encode("utf-8")
    sock.write(payload)
    sock.flush()
    sock.waitForBytesWritten(500)
    sock.disconnectFromServer()
    return True


def main() -> int:
    args = sys.argv[1:]
    if "--self-test" in args:
        out_path = ""
        if "--self-test-out" in args:
            idx = args.index("--self-test-out")
            if idx + 1 < len(args):
                out_path = args[idx + 1]
        return _run_self_test(out_path)

    _set_windows_app_id()

    if "--uninstall" in args:
        return _run_uninstaller()

    initial_files = [arg for arg in args if not arg.startswith("-")]
    if "--new-instance" not in args:
        if _try_forward_to_running_instance(initial_files):
            return 0

    ensure_dirs()
    configure_high_dpi()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_ORG)
    icon_p = get_app_icon_path()
    if icon_p.exists():
        app.setWindowIcon(QIcon(str(icon_p)))

    from app.ui.main_window import MainWindow

    window = MainWindow(initial_files=initial_files)

    ipc_server: QLocalServer | None = None
    if "--new-instance" not in args:
        QLocalServer.removeServer(_IPC_SERVER_NAME)
        ipc_server = QLocalServer(app)
        if ipc_server.listen(_IPC_SERVER_NAME):
            def _on_new_ipc_conn() -> None:
                while ipc_server.hasPendingConnections():
                    conn = ipc_server.nextPendingConnection()
                    if conn is None:
                        continue
                    conn.waitForReadyRead(250)
                    raw = bytes(conn.readAll()).decode("utf-8", errors="ignore").strip()
                    conn.close()
                    files: list[str] = []
                    if raw:
                        try:
                            data = json.loads(raw.splitlines()[0])
                            if isinstance(data, dict) and isinstance(data.get("files"), list):
                                files = [str(f) for f in data["files"] if f]
                        except Exception:
                            pass
                    window.handle_external_open(files)

            ipc_server.newConnection.connect(_on_new_ipc_conn)

    window.show()
    try:
        return app.exec()
    finally:
        if ipc_server is not None:
            ipc_server.close()


if __name__ == "__main__":
    raise SystemExit(main())
