"""Снимок панели через PrintWindow: запись на 2-й секунде и распознавание.

Запуск: .venv\\Scripts\\python.exe этот-файл <куда-положить-папку>
"""
import ctypes
import sys
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, r'D:\tools\my-old-transcribator')

from PIL import Image  # noqa: E402

from dictation.status_panel import StatusPanel  # noqa: E402


def grab(window) -> Image.Image:
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    window.update_idletasks()
    hwnd = window.winfo_id()
    parent = user32.GetParent(hwnd) or hwnd
    rect = wintypes.RECT()
    user32.GetWindowRect(parent, ctypes.byref(rect))
    width = max(1, rect.right - rect.left)
    height = max(1, rect.bottom - rect.top)
    window_dc = user32.GetWindowDC(parent)
    mem_dc = gdi32.CreateCompatibleDC(window_dc)
    bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
    gdi32.SelectObject(mem_dc, bitmap)

    class _Header(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", ctypes.c_long),
            ("biHeight", ctypes.c_long),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", ctypes.c_long),
            ("biYPelsPerMeter", ctypes.c_long),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    header = _Header()
    header.biSize = ctypes.sizeof(_Header)
    header.biWidth = width
    header.biHeight = -height
    header.biPlanes = 1
    header.biBitCount = 32
    buffer = ctypes.create_string_buffer(width * height * 4)
    try:
        user32.PrintWindow(parent, mem_dc, 2)
        gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer, ctypes.byref(header), 0)
        image = Image.frombuffer(
            "RGBA", (width, height), buffer, "raw", "BGRA", 0, 1
        ).convert("RGB")
    finally:
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(parent, window_dc)
    return image


def main(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    panel = StatusPanel(ai_enabled=False, ai_ready=True, style="black", theme="dark")
    window = panel._window
    try:
        panel.reset_session()
        panel.update("recording")
        time.sleep(2.2)
        panel._render()
        time.sleep(0.3)
        image = grab(window)
        image.resize((image.width * 2, image.height * 2), Image.LANCZOS).save(
            out_dir / "панель-запись-2сек-x2.png"
        )
        print("запись:", image.size, "сохранено")
        panel.update("transcribing", "12 из 34 с", 0.38)
        time.sleep(0.6)
        panel._render()
        time.sleep(0.3)
        image = grab(window)
        image.resize((image.width * 2, image.height * 2), Image.LANCZOS).save(
            out_dir / "панель-распознавание-x2-printwindow.png"
        )
        print("распознавание:", image.size, "сохранено")
    finally:
        panel.stop()
        time.sleep(0.3)


if __name__ == "__main__":
    tk._default_root = None
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "."))
    import os

    sys.stdout.flush()
    os._exit(0)
