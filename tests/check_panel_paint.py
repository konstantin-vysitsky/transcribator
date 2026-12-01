"""Панель на экране: рисунок действительно доходит до окна.

Запуск: `.venv\\Scripts\\python.exe tests\\check_panel_paint.py`

Панель заводится так же, как в приложении, показывается в состоянии записи и
проверяется по настоящему окну Windows:

- с окна снят признак слоя (`WS_EX_LAYERED`): слоёное окно показывает из себя
  одно место, и на экране остаётся чёрный прямоугольник вместо панели;
- в метке лежит картинка, и она заведена в Tk под своим именем — иначе метка
  выходит с пустым нутром;
- картинка в метке того же размера, что окно;
- в кадре панели и на снятом с экрана месте панели есть рисунок, а не один
  фон: цветов много, а не два-три.

Снимок ложится в `tests/panel-paint.png`. Проверку запускать, когда диктовка
не идёт: панель на время проверки встаёт низом справа, как настоящая.
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dictation.status_panel import StatusPanel  # noqa: E402

FAILURES: list[str] = []
EX_LAYERED = 0x00080000
SHOT = Path(__file__).resolve().parent / "panel-paint.png"
# Сколько разных цветов должно быть в кадре: у панели с подписями, полосой и
# ползунком их тысячи, у голого фона — единицы.
MIN_COLORS = 500

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
user32.GetDC.argtypes = [ctypes.c_void_p]
user32.GetDC.restype = ctypes.c_void_p
user32.GetWindowDC.argtypes = [wintypes.HWND]
user32.GetWindowDC.restype = ctypes.c_void_p
user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.PrintWindow.argtypes = [wintypes.HWND, ctypes.c_void_p, ctypes.c_uint]
user32.PrintWindow.restype = ctypes.c_bool
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long
user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
user32.GetAncestor.restype = wintypes.HWND
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
gdi32.SelectObject.restype = ctypes.c_void_p
gdi32.BitBlt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         ctypes.c_void_p, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
gdi32.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
                            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
gdi32.DeleteDC.argtypes = [ctypes.c_void_p]


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("  ок   " if condition else "  ПЛОХО ") + name + ("" if condition else f" {detail}"))
    if not condition:
        FAILURES.append(name)


def window_picture(window):
    """Что окно панели действительно вывело: снимок самого окна Windows.

    Экранный снимок панели на этой машине врёт (место панели приходит пустым
    или чужим), а `PrintWindow` отдаёт то, что окно нарисовало. Вызывать
    только в потоке панели.
    """
    from PIL import Image

    window.update_idletasks()
    handle = int(user32.GetAncestor(wintypes.HWND(window.winfo_id()), 2))
    rect = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(handle), ctypes.byref(rect))
    width = max(1, rect.right - rect.left)
    height = max(1, rect.bottom - rect.top)
    window_dc = user32.GetWindowDC(wintypes.HWND(handle))
    mem = gdi32.CreateCompatibleDC(window_dc)
    bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
    gdi32.SelectObject(mem, bitmap)
    try:
        user32.PrintWindow(wintypes.HWND(handle), mem, 2)
        header = (ctypes.c_byte * 40)()
        head = ctypes.cast(header, ctypes.POINTER(ctypes.c_uint32))
        head[0] = 40
        head[1] = width
        head[2] = -height
        head[3] = 1 | (32 << 16)
        pixels = (ctypes.c_byte * (width * height * 4))()
        gdi32.GetDIBits(mem, bitmap, 0, height, pixels, header, 0)
        return Image.frombuffer("RGBA", (width, height), pixels, "raw", "BGRA", 0, 1).convert("RGB")
    finally:
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(wintypes.HWND(handle), window_dc)


def window_rect(window):
    """Где окно стоит на экране по слову Windows, а не по полям панели."""
    handle = int(user32.GetAncestor(wintypes.HWND(window.winfo_id()), 2))
    rect = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(handle), ctypes.byref(rect))
    return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)


def in_panel_thread(root, callback):
    """Выполнить разговор с Tk в потоке панели и дождаться ответа."""
    done = threading.Event()
    result: dict = {}

    def wrapper() -> None:
        try:
            result["value"] = callback()
        except Exception as error:  # noqa: BLE001
            result["value"] = error
        finally:
            done.set()

    root.after(0, wrapper)
    done.wait(timeout=10.0)
    return result.get("value")


def main() -> int:
    panel = StatusPanel(
        on_abort=lambda: None,
        on_stop_recording=lambda: None,
        on_toggle_ai=lambda: None,
        on_edit_prompt=lambda: None,
        ai_enabled=True,
        ai_ready=True,
        style="black",
        theme="dark",
    )
    try:
        time.sleep(0.8)
        panel.update("recording")
        time.sleep(2.0)
        root = panel._root
        window = panel._window
        label = panel._label
        if root is None or window is None or label is None:
            check("панель построила окно", False, "окна или метки нет")
            return 1

        def snapshot() -> tuple[str, list[str], int, int, int, int]:
            """Имя картинки, имена в Tk и размеры — одним заходом в поток панели.

            Читать по одному вызову нельзя: между ними панель успевает
            перерисовать кадр, и прошлая картинка уже удалена — проверка
            получает «image "pyimage38" doesn't exist» и падает не по делу.
            """
            current = str(label.cget("image")) or ""
            known = [str(item) for item in root.tk.call("image", "names")]
            width, height = (int(root.tk.call("image", "width", current)),
                             int(root.tk.call("image", "height", current))) if current else (-1, -1)
            return (current, known, width, height,
                    int(window.winfo_width()), int(window.winfo_height()))

        live = in_panel_thread(root, snapshot)
        if isinstance(live, Exception):
            time.sleep(0.15)
            live = in_panel_thread(root, snapshot)
        if isinstance(live, Exception):
            check("кадр панели прочитан", False, repr(live))
            name, names, image_w, image_h, win_w, win_h = "", [], -1, -1, 0, 0
        else:
            name, names, image_w, image_h, win_w, win_h = live

        check("в метке есть картинка", bool(name), f"имя={name!r}")
        check("картинка заведена в Tk под своим именем", name in names,
              f"имя={name!r}, имена={names}")
        check("картинка в метке размером с окно", (image_w, image_h) == (win_w, win_h),
              f"картинка={image_w}x{image_h}, окно={win_w}x{win_h}")

        def extended() -> int:
            handle = int(user32.GetAncestor(wintypes.HWND(window.winfo_id()), 2))
            return int(user32.GetWindowLongW(wintypes.HWND(handle), -20))

        ex = in_panel_thread(root, extended)
        if isinstance(ex, Exception):
            check("вид окна прочитан", False, repr(ex))
            ex = 0
        check("окно не слоёное", not (ex & EX_LAYERED), f"расширенный вид={hex(ex)}")

        frame = panel._frame_image
        colors_frame = len(frame.convert("RGB").getcolors(maxcolors=200000) or []) if frame else 0
        check("в кадре панели есть рисунок", colors_frame >= MIN_COLORS, f"цветов={colors_frame}")

        box = getattr(panel, "_shown_box", None)
        rect = in_panel_thread(root, lambda: window_rect(window))
        print(f"  место панели по Windows: {rect}, по панели: {box}")
        picture = in_panel_thread(root, lambda: window_picture(window))
        if isinstance(picture, Exception) or picture is None:
            check("окно панели снято", False, f"снимок окна не вышел: {picture!r}")
        else:
            picture.save(SHOT)
            colors_window = len(picture.getcolors(maxcolors=200000) or [])
            check("в окне панели рисунок, а не один фон", colors_window >= MIN_COLORS,
                  f"цветов={colors_window}, снимок={SHOT}")
            print(f"  снимок окна панели: {SHOT}")
    finally:
        # Гасим панель и дожидаемся, пока поток Tk уберёт разговор с Tcl: иначе
        # уборка попадает не в тот поток и процесс падает на выходе.
        try:
            panel.stop_safely()
        except Exception as error:  # noqa: BLE001
            print(f"  панель остановлена с заминкой: {error}")
        time.sleep(0.5)

    print()
    if FAILURES:
        print(f"ПРОВАЛЕНО: {len(FAILURES)}")
        for name in FAILURES:
            print(f"  - {name}")
        code = 1
    else:
        print("Всё прошло.")
        code = 0
    # Выход мимо уборки Tk: панель погашена, а разговор с Tcl в этом процессе
    # убирать некому — обычный выход падает на «async handler deleted by the
    # wrong thread», и код возврата теряется. Всё, что проверка хотела
    # сказать, уже сказано.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


if __name__ == "__main__":
    main()
