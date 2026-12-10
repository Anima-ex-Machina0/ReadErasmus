# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Anima ex Machina
"""Dual-mode (Native Windows + Portable) GUI Installer for ReadErasmus."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import zipfile

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.i18n import (  # noqa: E402
    SUPPORTED_LANGUAGES,
    detect_system_language,
    get_language,
    get_language_info,
    set_language,
    tr,
    write_install_lang_hint,
)
from app.windows_integration import (  # noqa: E402
    ALL_ASSOCIATED_EXTENSIONS,
    APP_DISPLAY_NAME,
    can_write_directory,
    cleanup_legacy_readera_studio_install,
    create_windows_shortcut,
    get_desktop_dir,
    get_start_menu_programs_dir,
    is_user_admin,
    launch_unelevated,
    open_windows_default_apps_settings,
    register_file_associations,
    register_uninstall_entry,
    relaunch_elevated,
)

APP_VERSION = "1.2.0"


def _find_payload_zip() -> Path:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(Path(sys._MEIPASS) / "payload.zip")
    here = Path(__file__).resolve().parent
    candidates.extend([here / "payload.zip", here.parent / "build" / "payload.zip"])
    for cand in candidates:
        if cand.is_file():
            return cand
    raise FileNotFoundError(tr("Не найден встроенный архив payload.zip для установки."))


def _find_installed_icon(target_dir: Path, exe_path: Path) -> Path:
    for cand in (
        target_dir / "_internal" / "app" / "assets" / "readerasmus.ico",
        target_dir / "app" / "assets" / "readerasmus.ico",
    ):
        if cand.is_file():
            return cand
    return exe_path


def _find_installer_icon() -> Path | None:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(Path(sys._MEIPASS) / "app" / "assets" / "readerasmus.ico")
    here = Path(__file__).resolve().parent.parent
    candidates.append(here / "app" / "assets" / "readerasmus.ico")
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _default_native_dir() -> Path:
    pf = os.environ.get("ProgramFiles") or r"C:\Program Files"
    return Path(pf) / "ReadErasmus"


def _default_portable_dir() -> Path:
    return get_desktop_dir() / "ReadErasmus_Portable"


def perform_install(
    target_dir: Path,
    mode: str,
    create_desktop: bool,
    create_start_menu: bool,
    associate_files: bool,
    register_system: bool = True,
    progress_cb=None,
) -> dict:
    """Extract ReadErasmus payload and configure Native or Portable installation."""
    payload = _find_payload_zip()
    dst = Path(target_dir).resolve()
    dst.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(payload, "r") as zf:
        members = zf.infolist()
        total = max(1, len(members))
        for idx, member in enumerate(members, start=1):
            zf.extract(member, dst)
            if progress_cb and (idx == 1 or idx == total or idx % 20 == 0):
                progress_cb(idx, total, tr("Распаковка файлов ({cur} / {total})...", cur=idx, total=total))

    write_install_lang_hint(dst, get_language())

    marker = dst / "portable.mode"
    if mode == "portable":
        marker.write_text("ReadErasmus Portable Mode: keep data/ alongside ReadErasmus.exe\n", encoding="utf-8")
        (dst / "data").mkdir(parents=True, exist_ok=True)
    else:
        marker.unlink(missing_ok=True)

    exe_path = dst / "ReadErasmus.exe"
    icon_path = _find_installed_icon(dst, exe_path)

    if progress_cb:
        progress_cb(1, 1, tr("Создание ярлыков и настройка Windows..."))

    if create_desktop and exe_path.is_file():
        create_windows_shortcut(
            get_desktop_dir() / f"{APP_DISPLAY_NAME}.lnk",
            exe_path,
            working_dir=dst,
            icon_path=icon_path,
            description=tr("Чтение, OCR и работа с документами"),
        )

    if mode == "native" and create_start_menu and exe_path.is_file():
        sm_dir = get_start_menu_programs_dir() / APP_DISPLAY_NAME
        create_windows_shortcut(
            sm_dir / f"{APP_DISPLAY_NAME}.lnk",
            exe_path,
            working_dir=dst,
            icon_path=icon_path,
            description=tr("Чтение, OCR и работа с документами"),
        )
        create_windows_shortcut(
            sm_dir / f"{tr('Удалить')} {APP_DISPLAY_NAME}.lnk",
            exe_path,
            arguments="--uninstall",
            working_dir=dst,
            icon_path=icon_path,
            description=tr("Удалить {app}", app=APP_DISPLAY_NAME),
        )

    assoc_result = {"registered": 0, "immediate_defaults": [], "needs_windows_confirm": []}
    if register_system and exe_path.is_file():
        if mode == "native":
            cleanup_legacy_readera_studio_install(remove_install_dirs=True, notify_shell=False)
            register_uninstall_entry(dst, exe_path, APP_VERSION, icon_path=icon_path)
        if associate_files:
            assoc_result = register_file_associations(
                exe_path,
                extensions=ALL_ASSOCIATED_EXTENSIONS,
                icon_path=icon_path,
                notify_shell=True,
            )

    return {
        "target_dir": str(dst),
        "exe_path": str(exe_path),
        "mode": mode,
        "assoc": assoc_result,
    }


class InstallerApp:
    """Dark-themed ReadErasmus dual-mode Windows installer."""

    BG = "#161920"
    CARD = "#1F2430"
    FG = "#E5E7EB"
    MUTED = "#9CA3AF"
    ACCENT = "#E59A2B"
    ACCENT_DARK = "#111317"

    def __init__(self, auto_cfg: dict | None = None) -> None:
        self.root = tk.Tk()
        self.root.title(tr("Установка {app} {ver}", app=APP_DISPLAY_NAME, ver=APP_VERSION))
        self.root.configure(bg=self.BG)

        ico = _find_installer_icon()
        if ico is not None:
            try:
                self.root.iconbitmap(str(ico))
            except Exception:
                pass

        self.lang_var = tk.StringVar(value=get_language_info().native_name)
        self.mode_var = tk.StringVar(value="native")
        self.path_var = tk.StringVar(value=str(_default_native_dir()))
        self.chk_desktop_var = tk.BooleanVar(value=True)
        self.chk_start_var = tk.BooleanVar(value=True)
        self.chk_assoc_var = tk.BooleanVar(value=True)
        self.chk_launch_var = tk.BooleanVar(value=True)

        self._installing = False
        self._install_result: dict | None = None
        self._build_ui()
        self._on_mode_changed()
        self._fit_window_geometry()

        if auto_cfg:
            self.mode_var.set(str(auto_cfg.get("mode", "native")))
            self._on_mode_changed()
            if auto_cfg.get("target"):
                self.path_var.set(str(auto_cfg["target"]))
            self.chk_desktop_var.set(bool(auto_cfg.get("desktop", True)))
            self.chk_start_var.set(bool(auto_cfg.get("start_menu", True)))
            self.chk_assoc_var.set(bool(auto_cfg.get("assoc", True)))
            self.chk_launch_var.set(bool(auto_cfg.get("launch", True)))
            self.root.after(150, self._start_install)

    def _fit_window_geometry(self) -> None:
        self.root.update_idletasks()
        scr_w = max(640, self.root.winfo_screenwidth() - 40)
        scr_h = max(560, self.root.winfo_screenheight() - 60)
        w = min(scr_w, max(670, self.root.winfo_reqwidth() + 16))
        h = min(scr_h, max(580, self.root.winfo_reqheight() + 16))
        self.root.geometry(f"{w}x{h}")
        self.root.minsize(640, min(h, 560))
        self.root.resizable(True, True)

    def _on_language_selected(self, _event=None) -> None:
        if self._installing:
            return
        chosen_name = self.lang_var.get()
        matched = next((l.code for l in SUPPORTED_LANGUAGES if l.native_name == chosen_name), "")
        if not matched or matched == get_language():
            return
        set_language(matched)
        self.root.title(tr("Установка {app} {ver}", app=APP_DISPLAY_NAME, ver=APP_VERSION))
        for child in list(self.root.winfo_children()):
            child.destroy()
        self._build_ui()
        self._on_mode_changed()
        self._fit_window_geometry()

    def _build_ui(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TProgressbar", troughcolor="#111317", background=self.ACCENT, bordercolor="#2B313F")

        # Reserve bottom footer & progress FIRST so action buttons are never clipped
        self.foot = tk.Frame(self.root, bg=self.BG, padx=22, pady=12)
        self.foot.pack(fill="x", side="bottom")
        self.btn_win_defaults = tk.Button(
            self.foot,
            text=tr("Приложения по умолчанию Windows"),
            command=open_windows_default_apps_settings,
            font=("Segoe UI", 9),
            bg="#2B313F",
            fg=self.FG,
            relief="flat",
            padx=10,
            pady=6,
            cursor="hand2",
        )
        self.btn_install = tk.Button(
            self.foot,
            text=tr("Установить"),
            command=self._start_install,
            font=("Segoe UI", 10, "bold"),
            bg=self.ACCENT,
            fg=self.ACCENT_DARK,
            activebackground="#F59E0B",
            activeforeground=self.ACCENT_DARK,
            relief="flat",
            padx=18,
            pady=6,
            cursor="hand2",
        )
        self.btn_close = tk.Button(
            self.foot,
            text=tr("Отмена"),
            command=self.root.destroy,
            font=("Segoe UI", 10),
            bg="#2B313F",
            fg=self.FG,
            relief="flat",
            padx=14,
            pady=6,
            cursor="hand2",
        )
        self.btn_close.pack(side="right")
        self.btn_install.pack(side="right", padx=(0, 8))

        prog_frame = tk.Frame(self.root, bg=self.BG, padx=22, pady=4)
        prog_frame.pack(fill="x", side="bottom")
        self.lbl_status = tk.Label(prog_frame, text=tr("Готово к установке."), font=("Segoe UI", 9), fg=self.MUTED, bg=self.BG)
        self.lbl_status.pack(anchor="w")
        self.pbar = ttk.Progressbar(prog_frame, mode="determinate", maximum=100)
        self.pbar.pack(fill="x", pady=(4, 0))

        # Header + Language selector
        hdr = tk.Frame(self.root, bg=self.BG, padx=22, pady=14)
        hdr.pack(fill="x")
        hdr_top = tk.Frame(hdr, bg=self.BG)
        hdr_top.pack(fill="x")
        tk.Label(
            hdr_top,
            text=f"{APP_DISPLAY_NAME}  {APP_VERSION}",
            font=("Segoe UI", 17, "bold"),
            fg=self.ACCENT,
            bg=self.BG,
        ).pack(side="left", anchor="w")

        lang_box = tk.Frame(hdr_top, bg=self.BG)
        lang_box.pack(side="right", anchor="e")
        tk.Label(lang_box, text=tr("Язык:"), font=("Segoe UI", 9), fg=self.MUTED, bg=self.BG).pack(side="left", padx=(0, 6))
        self.lang_combo = ttk.Combobox(
            lang_box,
            textvariable=self.lang_var,
            values=[l.native_name for l in SUPPORTED_LANGUAGES],
            state="readonly",
            width=18,
            font=("Segoe UI", 9),
        )
        self.lang_combo.pack(side="left")
        self.lang_combo.bind("<<ComboboxSelected>>", self._on_language_selected)

        tk.Label(
            hdr,
            text=tr("Читалка, редактор, OCR-оцифровка и умное оглавление для PDF, DJVU, FB2, EPUB, DOCX, CBZ"),
            font=("Segoe UI", 9),
            fg=self.MUTED,
            bg=self.BG,
            wraplength=590,
            justify="left",
        ).pack(anchor="w", pady=(2, 0))

        # Mode card
        mode_card = tk.Frame(self.root, bg=self.CARD, highlightbackground="#2B313F", highlightthickness=1, padx=14, pady=10)
        mode_card.pack(fill="x", padx=22, pady=(0, 8))
        tk.Label(
            mode_card, text=tr("1. Вариант установки"), font=("Segoe UI", 10, "bold"), fg=self.FG, bg=self.CARD
        ).pack(anchor="w", pady=(0, 6))

        rb_nat = tk.Radiobutton(
            mode_card,
            text=tr("Нативная установка в Windows (рекомендуется)"),
            variable=self.mode_var,
            value="native",
            command=self._on_mode_changed,
            font=("Segoe UI", 10, "bold"),
            fg=self.FG,
            bg=self.CARD,
            selectcolor=self.BG,
            activebackground=self.CARD,
            activeforeground=self.ACCENT,
        )
        rb_nat.pack(anchor="w")
        tk.Label(
            mode_card,
            text=tr("Установка в Program Files, ярлыки в «Пуск», открытие документов по умолчанию (данные в AppData)."),
            font=("Segoe UI", 9),
            fg=self.MUTED,
            bg=self.CARD,
            wraplength=570,
            justify="left",
        ).pack(anchor="w", padx=(22, 0), pady=(0, 6))

        rb_port = tk.Radiobutton(
            mode_card,
            text=tr("Портативная установка (Portable — можно на флешку)"),
            variable=self.mode_var,
            value="portable",
            command=self._on_mode_changed,
            font=("Segoe UI", 10, "bold"),
            fg=self.FG,
            bg=self.CARD,
            selectcolor=self.BG,
            activebackground=self.CARD,
            activeforeground=self.ACCENT,
        )
        rb_port.pack(anchor="w")
        tk.Label(
            mode_card,
            text=tr("Полностью автономная папка: библиотека, обложки и настройки хранятся в ./data рядом с .exe."),
            font=("Segoe UI", 9),
            fg=self.MUTED,
            bg=self.CARD,
            wraplength=570,
            justify="left",
        ).pack(anchor="w", padx=(22, 0))

        # Folder chooser card
        path_card = tk.Frame(self.root, bg=self.CARD, highlightbackground="#2B313F", highlightthickness=1, padx=14, pady=10)
        path_card.pack(fill="x", padx=22, pady=(0, 8))
        tk.Label(path_card, text=tr("2. Папка установки"), font=("Segoe UI", 10, "bold"), fg=self.FG, bg=self.CARD).pack(
            anchor="w", pady=(0, 6)
        )
        prow = tk.Frame(path_card, bg=self.CARD)
        prow.pack(fill="x")
        self.entry_path = tk.Entry(
            prow,
            textvariable=self.path_var,
            font=("Segoe UI", 10),
            bg="#111317",
            fg=self.FG,
            insertbackground=self.FG,
            relief="flat",
            highlightbackground="#2B313F",
            highlightthickness=1,
        )
        self.entry_path.pack(side="left", fill="x", expand=True, ipady=4)
        self.btn_browse = tk.Button(
            prow,
            text=tr("Обзор..."),
            command=self._browse_dir,
            font=("Segoe UI", 9),
            bg="#2B313F",
            fg=self.FG,
            activebackground="#374151",
            activeforeground=self.FG,
            relief="flat",
            padx=12,
            pady=4,
            cursor="hand2",
        )
        self.btn_browse.pack(side="left", padx=(8, 0))

        # Options card
        opts_card = tk.Frame(self.root, bg=self.CARD, highlightbackground="#2B313F", highlightthickness=1, padx=14, pady=10)
        opts_card.pack(fill="x", padx=22, pady=(0, 6))
        tk.Label(opts_card, text=tr("3. Интеграция с Windows"), font=("Segoe UI", 10, "bold"), fg=self.FG, bg=self.CARD).pack(
            anchor="w", pady=(0, 4)
        )
        self.chk_desktop = self._make_chk(opts_card, tr("Создать ярлык на Рабочем столе"), self.chk_desktop_var)
        self.chk_start = self._make_chk(opts_card, tr("Создать ярлык в меню «Пуск» (и деинсталлятор)"), self.chk_start_var)
        self.chk_assoc = self._make_chk(
            opts_card,
            tr("Назначить программой по умолчанию для PDF, DJVU, FB2, EPUB, DOCX, CBZ и др."),
            self.chk_assoc_var,
        )
        self.chk_launch = self._make_chk(opts_card, tr("Запустить ReadErasmus после установки"), self.chk_launch_var)

    def _make_chk(self, parent: tk.Widget, text: str, var: tk.BooleanVar) -> tk.Checkbutton:
        cb = tk.Checkbutton(
            parent,
            text=text,
            variable=var,
            font=("Segoe UI", 9),
            fg=self.FG,
            bg=self.CARD,
            selectcolor=self.BG,
            activebackground=self.CARD,
            activeforeground=self.FG,
            disabledforeground="#6B7280",
            wraplength=580,
            justify="left",
        )
        cb.pack(anchor="w", pady=1)
        return cb

    def _on_mode_changed(self) -> None:
        if self._installing:
            return
        mode = self.mode_var.get()
        cur = self.path_var.get().strip()
        nat_def = str(_default_native_dir())
        port_def = str(_default_portable_dir())
        if mode == "portable":
            if cur == nat_def or not cur:
                self.path_var.set(port_def)
            self.chk_start_var.set(False)
            self.chk_start.configure(state="disabled")
            self.chk_assoc_var.set(False)
        else:
            if cur == port_def or not cur:
                self.path_var.set(nat_def)
            self.chk_start.configure(state="normal")
            self.chk_start_var.set(True)
            self.chk_assoc_var.set(True)

    def _browse_dir(self) -> None:
        chosen = filedialog.askdirectory(title=tr("Выберите папку установки"), initialdir=self.path_var.get() or None)
        if chosen:
            p = Path(chosen)
            if self.mode_var.get() == "portable" and p.name.lower() != "readerasmus_portable":
                p = p / "ReadErasmus_Portable"
            elif self.mode_var.get() == "native" and "readerasmus" not in p.name.lower():
                p = p / "ReadErasmus"
            self.path_var.set(str(p))

    def _start_install(self) -> None:
        if self._installing:
            return
        target = self.path_var.get().strip()
        if not target:
            messagebox.showwarning(tr("Папка не указана"), tr("Укажите папку для установки."))
            return

        mode = self.mode_var.get()
        c_desk = self.chk_desktop_var.get()
        c_start = self.chk_start_var.get()
        c_assoc = self.chk_assoc_var.get()
        c_launch = self.chk_launch_var.get()

        if not can_write_directory(Path(target)):
            if not is_user_admin():
                elev_args = [
                    "--auto-install",
                    "--lang",
                    get_language(),
                    "--mode",
                    mode,
                    "--target",
                    target,
                    "--desktop",
                    "1" if c_desk else "0",
                    "--start-menu",
                    "1" if c_start else "0",
                    "--assoc",
                    "1" if c_assoc else "0",
                    "--launch",
                    "1" if c_launch else "0",
                ]
                if getattr(sys, "frozen", False):
                    elev_exe = Path(sys.executable).resolve()
                else:
                    elev_exe = Path(sys.executable).resolve()
                    elev_args = [str(Path(__file__).resolve()), *elev_args]
                if relaunch_elevated(elev_exe, elev_args):
                    self.root.destroy()
                    return
            messagebox.showwarning(
                tr("Требуются права администратора"),
                tr(
                    "Для установки в Program Files требуются права администратора Windows (UAC).\n"
                    "Подтвердите запрос администратора, выберите другую папку или переключитесь на портативный режим."
                ),
            )
            return

        self._installing = True
        self.lang_combo.configure(state="disabled")
        self.btn_install.configure(state="disabled", text=tr("Установка..."))
        self.btn_browse.configure(state="disabled")
        self.entry_path.configure(state="disabled")
        self.btn_close.configure(state="disabled")

        def worker() -> None:
            def prog(cur: int, tot: int, msg: str) -> None:
                pct = int(round(100.0 * cur / max(1, tot)))
                self.root.after(0, lambda p=pct, m=msg: self._update_progress(p, m))

            try:
                res = perform_install(
                    Path(target),
                    mode=mode,
                    create_desktop=c_desk,
                    create_start_menu=c_start,
                    associate_files=c_assoc,
                    register_system=True,
                    progress_cb=prog,
                )
                self.root.after(0, lambda r=res: self._on_finished(r))
            except Exception as exc:
                self.root.after(0, lambda e=str(exc): self._on_error(e))

        threading.Thread(target=worker, daemon=True).start()

    def _update_progress(self, pct: int, msg: str) -> None:
        self.pbar["value"] = pct
        self.lbl_status.configure(text=msg, fg=self.ACCENT)

    def _on_error(self, err: str) -> None:
        self._installing = False
        self.lang_combo.configure(state="readonly")
        self.btn_install.configure(state="normal", text=tr("Установить"))
        self.btn_browse.configure(state="normal")
        self.entry_path.configure(state="normal")
        self.btn_close.configure(state="normal")
        self.lbl_status.configure(text=tr("Ошибка установки"), fg="#EF4444")
        messagebox.showerror(tr("Ошибка установки"), err)

    def _on_finished(self, res: dict) -> None:
        self._installing = False
        self._install_result = res
        self.pbar["value"] = 100
        need_win = res.get("assoc", {}).get("needs_windows_confirm", [])
        if need_win:
            self.lbl_status.configure(
                text=tr("Установлено! Для PDF/DOCX при необходимости выберите ReadErasmus в параметрах Windows."),
                fg="#34D399",
            )
            self.btn_win_defaults.pack(side="left")
        else:
            self.lbl_status.configure(text=tr("Установка успешно завершена: {path}", path=res["target_dir"]), fg="#34D399")

        self.btn_install.configure(state="normal", text=tr("Готово"), command=self._finish_and_maybe_launch)
        self.btn_close.configure(state="normal", text=tr("Закрыть"))

    def _finish_and_maybe_launch(self) -> None:
        if self.chk_launch_var.get() and self._install_result:
            exe = Path(self._install_result["exe_path"])
            if exe.is_file():
                launch_unelevated(exe)
        self.root.destroy()

    def run(self) -> int:
        self.root.mainloop()
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="ReadErasmus Dual Installer")
    parser.add_argument("--headless-portable", default="", help="Extract portable build into directory without UI")
    parser.add_argument("--headless-native", default="", help="Extract native build into directory without UI")
    parser.add_argument("--no-registry", action="store_true", help="Skip Windows registry changes in headless mode")
    parser.add_argument("--gui-smoke-test", action="store_true", help="Instantiate InstallerApp GUI and exit")
    parser.add_argument("--auto-install", action="store_true", help="Start GUI installation automatically")
    parser.add_argument("--lang", default="", help="UI language code (or 'auto')")
    parser.add_argument("--mode", default="native", choices=("native", "portable"))
    parser.add_argument("--target", default="")
    parser.add_argument("--desktop", default="1")
    parser.add_argument("--start-menu", default="1")
    parser.add_argument("--assoc", default="1")
    parser.add_argument("--launch", default="1")
    args = parser.parse_args()

    set_language(args.lang or detect_system_language())

    if args.gui_smoke_test:
        app = InstallerApp()
        app.root.update_idletasks()
        app.root.update()
        assert "Program Files" in app.path_var.get(), f"Expected Program Files default, got {app.path_var.get()}"
        assert "ReadErasmus" in app.path_var.get(), f"Expected ReadErasmus default, got {app.path_var.get()}"
        assert app.btn_install.winfo_ismapped(), "btn_install is not mapped"
        assert app.btn_install.winfo_width() > 40 and app.btn_install.winfo_height() > 20, "btn_install collapsed"
        assert (
            app.foot.winfo_y() + app.foot.winfo_height() <= app.root.winfo_height()
        ), f"Footer clipped: {app.foot.winfo_y()}+{app.foot.winfo_height()} > {app.root.winfo_height()}"
        app.mode_var.set("portable")
        app._on_mode_changed()
        app.root.update_idletasks()
        app.mode_var.set("native")
        app._on_mode_changed()
        app.root.update_idletasks()
        app.root.destroy()
        return 0

    if args.headless_portable:
        res = perform_install(
            Path(args.headless_portable),
            mode="portable",
            create_desktop=False,
            create_start_menu=False,
            associate_files=False,
            register_system=not args.no_registry,
        )
        print(res["exe_path"])
        return 0

    if args.headless_native:
        res = perform_install(
            Path(args.headless_native),
            mode="native",
            create_desktop=False,
            create_start_menu=False,
            associate_files=not args.no_registry,
            register_system=not args.no_registry,
        )
        print(res["exe_path"])
        return 0

    auto_cfg = None
    if args.auto_install:
        auto_cfg = {
            "mode": args.mode,
            "target": args.target or str(_default_native_dir()),
            "desktop": args.desktop == "1",
            "start_menu": args.start_menu == "1",
            "assoc": args.assoc == "1",
            "launch": args.launch == "1",
        }

    return InstallerApp(auto_cfg=auto_cfg).run()


if __name__ == "__main__":
    raise SystemExit(main())
