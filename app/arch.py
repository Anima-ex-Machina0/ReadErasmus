# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Anima ex Machina
"""Stdlib-only CPU/OS architecture detection and compatibility helpers for Windows."""

from __future__ import annotations

import ctypes
import os
import platform
import struct
from pathlib import Path

SUPPORTED_ARCHES: tuple[str, ...] = ("x64", "arm64", "x86")

# PE machine constants returned by IsWow64Process2
_IMAGE_FILE_MACHINE_I386 = 0x014C
_IMAGE_FILE_MACHINE_AMD64 = 0x8664
_IMAGE_FILE_MACHINE_ARM64 = 0xAA64


def get_process_arch() -> str:
    """Return architecture of the currently running Python/EXE process ('x86', 'arm64', or 'x64')."""
    if struct.calcsize("P") == 4:
        return "x86"
    mach = platform.machine().strip().lower()
    if mach in ("arm64", "aarch64"):
        return "arm64"
    return "x64"


def detect_windows_os_arch() -> str:
    """Detect native Windows OS architecture ('x86', 'arm64', or 'x64') even when running under WOW64."""
    if os.name == "nt":
        try:
            k32 = ctypes.windll.kernel32
            is_wow64_2 = getattr(k32, "IsWow64Process2", None)
            if is_wow64_2 is not None:
                proc_mach = ctypes.c_ushort(0)
                native_mach = ctypes.c_ushort(0)
                k32.GetCurrentProcess.restype = ctypes.c_void_p
                h_proc = k32.GetCurrentProcess()
                if is_wow64_2(ctypes.c_void_p(h_proc), ctypes.byref(proc_mach), ctypes.byref(native_mach)):
                    val = int(native_mach.value)
                    if val == _IMAGE_FILE_MACHINE_ARM64:
                        return "arm64"
                    if val == _IMAGE_FILE_MACHINE_AMD64:
                        return "x64"
                    if val == _IMAGE_FILE_MACHINE_I386:
                        return "x86"
        except Exception:
            pass

        env_arch = (
            os.environ.get("PROCESSOR_ARCHITEW6432")
            or os.environ.get("PROCESSOR_ARCHITECTURE")
            or ""
        ).strip().upper()
        if "ARM64" in env_arch or "AARCH64" in env_arch:
            return "arm64"
        if "AMD64" in env_arch or "X86_64" in env_arch or "EM64T" in env_arch:
            return "x64"
        if "86" in env_arch:
            return "x86"

    return get_process_arch()


def is_arch_compatible_with_os(target_arch: str, os_arch: str) -> bool:
    """Return True if a build for target_arch can run on host os_arch."""
    target = target_arch.strip().lower()
    host = os_arch.strip().lower()
    if host == "arm64":
        return target in ("arm64", "x64", "x86")
    if host == "x64":
        return target in ("x64", "x86")
    if host == "x86":
        return target == "x86"
    return target == host


def default_program_files_for_arch(target_arch: str, os_arch: str | None = None) -> Path:
    """Return appropriate Windows Program Files base folder for the chosen app architecture."""
    host = (os_arch or detect_windows_os_arch()).strip().lower()
    target = target_arch.strip().lower()
    if target in ("x64", "arm64"):
        base = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or r"C:\Program Files"
        return Path(base)
    if host in ("x64", "arm64"):
        base = os.environ.get("ProgramFiles(x86)") or os.environ.get("ProgramFiles") or r"C:\Program Files (x86)"
        return Path(base)
    base = os.environ.get("ProgramFiles") or r"C:\Program Files"
    return Path(base)


def get_arch_short_label(arch: str) -> str:
    """Return standardized technical display label for an architecture code."""
    norm = arch.strip().lower()
    if norm == "arm64":
        return "Windows ARM64"
    if norm == "x86":
        return "Windows 32-bit (x86)"
    return "Windows 64-bit (x64)"
