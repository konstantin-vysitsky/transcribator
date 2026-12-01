"""Панель: полосы хода начинают каждую диктовку с нуля.

Забыть сброс легко: `_render` рисует только то, что лежит в полях, и
заполненная полоса прошлой диктовки переезжает в новую.

Запуск: `.venv\\Scripts\\python.exe tests\\test_status_panel.py`

Кроме полей проверяется живая панель во время распознавания: нет «Готово»
и «Говорите…», переключатель «Обработка ИИ» остался и срабатывает, ползунка
автоотправки нет. Снимок ложится в `tests/panel-transcribing.png`.
"""

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dictation.status_panel import _LONG_PRESS_S, StatusPanel, _TkStatusPanel  # noqa: E402


class _Panel(_TkStatusPanel):
    """Панель без окна: только поля хода и их сброс."""

    def __init__(self) -> None:  # noqa: D107
        self._transcribe_done = True
        self._ai_result = True
        self._progress = 1.0
        self._shown = 1.0
        self._ai_progress = 1.0
        self._ai_shown = 1.0
        self._ai_note = "готово"
        self._ai_elapsed = 12.0
        self._ai_started = 0.0

    def _render(self) -> None:  # noqa: D102
        return


def _clear(panel: _Panel) -> None:
    _TkStatusPanel._clear_stages(panel)


def _reset(panel: _Panel) -> None:
    _TkStatusPanel._reset_stages(panel, "recording")


def test_clear_stages_zeroes_every_bar() -> None:
    panel = _Panel()
    _clear(panel)
    assert panel._shown == 0.0
    assert panel._progress == 0.0
    assert panel._ai_shown == 0.0
    assert panel._ai_progress == 0.0
    assert panel._transcribe_done is False
    assert panel._ai_result is None
    assert panel._ai_started > 0.0
    assert panel._ai_started <= time.monotonic()


def test_page_reports_empty_bars_after_clear() -> None:
    panel = _Panel()
    _clear(panel)
    assert panel._shown == 0.0 and panel._ai_shown == 0.0


def test_other_state_change_clears_bars() -> None:
    panel = _Panel()
    _reset(panel)
    assert panel._shown == 0.0
    assert panel._ai_shown == 0.0


def test_step_change_keeps_bars() -> None:
    panel = _Panel()
    _TkStatusPanel._reset_stages(panel, "transcribing")
    assert panel._shown == 1.0
    assert panel._ai_shown == 1.0


# --- живая панель: низ во время распознавания, переключение ИИ на ходу ----

_SR = 16000
FAILURES: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f" {detail}"))
    if not ok:
        FAILURES.append(name)


def _speech(seconds: float, level: float = 0.06) -> np.ndarray:
    """«Речь» для снимка полос: ровный звук, паузы между ним — тишина."""
    t = np.arange(int(seconds * _SR)) / _SR
    return (np.sin(2 * np.pi * 180.0 * t) * level).astype(np.float32)


def _silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * _SR), dtype=np.float32)


def test_panel_during_transcribing() -> None:
    """Пока идёт распознавание: нет «Готово», нет «Говорите», есть ИИ и крестик.

    Пастбище, которое проверка ловит: нижняя полоса с переключателем
    «Обработка ИИ» раньше пропадала на время распознавания, и человек не
    мог решить на ходу, идёт ли текст через модель.
    """
    import ctypes
    from ctypes import wintypes

    import numpy as np

    from dictation.status_panel import _DONE_W, _GAP, _ABORT

    print("панель во время распознавания:")
    panel = StatusPanel(ai_enabled=False, ai_ready=True)
    root = panel._root
    window = panel._window
    assert root is not None and window is not None
    try:
        panel.update("transcribing", "12 сек · ~8 сек осталось", 0.42)
        for _ in range(40):
            time.sleep(0.05)
            if panel._hit_ai is not None:
                break
        time.sleep(0.4)

        check("«Готово» на время распознавания убрано", panel._hit_stop is None, panel._hit_stop)
        check("переключатель ИИ остался виден", panel._hit_ai is not None, panel._hit_ai)
        # Ползунок — плашка на всю ширину и в нижней полосе панели, как и при
        # записи. Отдельной «полосы на всю ширину» у него больше нет: признак
        # `_bottom_ai_only` был от прежнего расклада с двумя ползунками.
        check("ползунка автоотправки на панели нет", panel._hit_auto is None)
        # Крестик: правый край, в 16 точках от края, 32 точки шириной.
        # Ползунок «Обработка ИИ» — правая половина полосы, как был до правки:
        # во всю ширину он выходил растянутым. Правый край у него тот же, что
        # у полосы, левый — на середине, с отступом между половинами.
        from dictation.status_panel import _CONTENT_W, _PANEL_PAD_X

        box = panel._hit_ai
        scale = panel._scale
        half = ((_CONTENT_W - _GAP) // 2) * scale
        right = (_PANEL_PAD_X + _CONTENT_W) * scale
        check(
            "переключатель внизу на правой половине, не во всю ширину",
            box is not None
            and abs(box[2] - right) <= 2
            and abs((box[2] - box[0]) - half) <= 2,
            box,
        )
        check(
            "крестик отмены на месте",
            panel._hit_abort is not None,
            panel._hit_abort,
        )
        check(
            # Крестик ходит по строке целиком, ползунок — ниже неё: по
            # вертикали они не смешиваются.
            "ИИ ниже крестика",
            box is not None
            and panel._hit_abort is not None
            and panel._hit_abort[3] <= box[1],
            (box, panel._hit_abort),
        )
        # Нажатие по ползунку ИИ, как живой клик: меняет состояние и уходит
        # наружу — main.py по нему решает, идёт ли текст через модель.
        clicks: list[bool] = []

        def notify(enabled: bool) -> None:
            clicks.append(enabled)

        panel._notify_toggle_ai = notify

        class _Event:
            widget = panel._label
            state = 0

            def __init__(self, hit) -> None:
                self.x = (hit[0] + hit[2]) // 2
                self.y = (hit[1] + hit[3]) // 2
                self.x_root = self.x
                self.y_root = self.y

        event = _Event(panel._hit_ai)
        panel._on_mouse_down(event)
        panel._on_release(event)
        check(
            "переключение ИИ во время распознавания сработало",
            panel.ai_enabled() is True and clicks == [True],
            (panel.ai_enabled(), clicks),
        )
        panel._on_mouse_down(event)
        panel._on_release(event)
        check(
            "выключение ИИ во время распознавания сработало",
            panel.ai_enabled() is False and clicks == [True, False],
            (panel.ai_enabled(), clicks),
        )

        # Долгое нажатие на тот же ползунок открывает окно промпта: это
        # один из входов в него, пункта «Промпт обработки…» в меню нет.
        # Порядок настоящий: нажали, держим, отпустили.
        opened: list[bool] = []
        panel._on_edit_prompt = lambda: opened.append(True)

        def press_and_release(hold_s: float) -> None:
            """Нажали, подержали, отпустили — всё событиями окна."""
            event = _Event(panel._hit_ai)
            panel._on_mouse_down(event)
            # Ждём в потоке Tk: отложенная задача «держим ещё» должна
            # отработать раньше отпускания, как в живом приложении. Плюс
            # небольшой запас, чтобы панель успела решить это наверняка.
            _ui_wait(root, hold_s + 0.15)
            panel._on_release(event)

        begin = len(clicks)
        press_and_release(0.05)
        check(
            "короткое нажатие переключает ИИ",
            len(clicks) == begin + 1 and opened == [],
            (clicks[begin:], opened),
        )
        press_and_release(_LONG_PRESS_S + 0.3)
        check("долгое нажатие открывает окно промпта", opened == [True], opened)
        check(
            "долгое нажатие ИИ не переключает",
            len(clicks) == begin + 1,
            clicks[begin:],
        )
        # Отпускание, которое потерялось: второе нажатие и отпускание не
        # должны открыть окно повторно.
        event = _Event(panel._hit_ai)
        panel._on_mouse_down(event)
        panel._on_release(event)
        check("после долгого окно не открывается повторно", opened == [True], opened)
        # Esc открывает окно, только пока панель на экране. Панель спрятана
        # (простой) — клавиша не должна открывать ничего невидимого.
        opened.clear()
        panel.update("idle")
        time.sleep(0.5)
        check("в простое панель спрятана", not panel._window_shown)
        panel._on_escape(None)
        check("спрятанная панель: Esc окно не открывает", opened == [], opened)
        panel.update("recording")
        time.sleep(0.5)
        check("панель снова на экране", panel._window_shown)
        panel._on_escape(None)
        check("видимая панель: Esc открывает окно промпта", opened == [True], opened)
        panel.update("transcribing", "12 сек · ~8 сек осталось", 0.42)
        time.sleep(0.4)

        # Обработка отменена на ходу (выключили ИИ посреди очереди абзацев):
        # строка об этом обязана дойти до журнала, а не только до консоли.
        import io as _io  # noqa: PLC0415
        import sys as _sys  # noqa: PLC0415
        import tempfile as _tempfile  # noqa: PLC0415

        import dictation.main as _main  # noqa: PLC0415
        from dictation import ai as _ai  # noqa: PLC0415
        from dictation import config as _config  # noqa: PLC0415

        tmp = _tempfile.TemporaryDirectory()
        original_path = _config.CONFIG_PATH
        original_local = _config.LOCAL_CONFIG_PATH

        class _Tee(_io.TextIOBase):
            def __init__(self) -> None:
                self.parts: list[str] = []

            def write(self, text: str) -> int:
                self.parts.append(text)
                return len(text)

        def run_finish(outcome: str, enabled: bool) -> tuple:
            original_process = _ai.process_text
            _ai.process_text = lambda *_a, **_k: ("Текст.", outcome)
            tee = _Tee()
            saved = _sys.stdout
            _sys.stdout = tee
            try:
                return _main.finish_ai(
                    text="Текст.",
                    raw_text="Текст.",
                    project_root=Path(tmp.name),
                    ai_enabled=lambda: enabled,
                    should_stop=lambda: False,
                    log=lambda message: _main.log_line(Path(tmp.name), message),
                )
            finally:
                _ai.process_text = original_process
                _sys.stdout = saved

        try:
            _config.CONFIG_PATH = Path(tmp.name) / "config.json"
            _config.LOCAL_CONFIG_PATH = Path(tmp.name) / "config.local.json"
            _config.CONFIG_PATH.write_text("{}", encoding="utf-8")
            journal = Path(tmp.name) / "dictation.log"

            result = run_finish(_ai.CANCELLED, True)
            written = journal.read_text(encoding="utf-8") if journal.exists() else ""
            print(f"       журнал отмены: {written.strip()[:120]!r}")
            check("отмена на ходу: вставлен распознанный текст", result[0] == "Текст.", result)
            check("отмена на ходу: ошибки нет", result[1] is None, result)
            check("отмена на ходу: не считается обработанным", result[2] is False, result)
            check(
                "отмена на ходу: строка в журнале",
                "отменена на ходу" in written,
                written[:200],
            )

            journal.unlink()
            result = run_finish("переписано", False)
            written = journal.read_text(encoding="utf-8") if journal.exists() else ""
            print(f"       журнал выключения: {written.strip()[:120]!r}")
            check("выключили во время запроса: распознанный текст", result[0] == "Текст.", result)
            check(
                "выключили во время запроса: строка в журнале",
                "выключена во время запроса" in written,
                written[:200],
            )
        finally:
            _config.CONFIG_PATH = original_path
            _config.LOCAL_CONFIG_PATH = original_local
            tmp.cleanup()

        # Снимок: на нём видно, что подписи-заголовка нет, «Готово» нет, полоса
        # ИИ есть.
        picture = _window_image(window, root)
        path = Path(__file__).resolve().parent / "panel-transcribing.png"
        picture.save(path)
        print(f"       снимок: {path}")
        # Надписей «Запись — говорите» и «Готово» на распознавании не рисуется:
        # проверяется не по снимку (в строке состояния стоит полоса хода, и
        # она даёт тёмные точки), а по списку того, что панель положила на
        # рисунок в этом кадре. По снимку видно только полосу — её и смотрим.
        texts = [text for text, _box in panel._texts]
        check(
            "«Готово» и «Говорите…» на распознавании не нарисованы",
            not any(("Готово" in text) or ("говорите" in text) for text in texts),
            texts,
        )
        check(
            "подпись хода нарисована",
            any("сек" in text for text in texts),
            texts,
        )
        switch_box = panel._hit_ai
        assert switch_box is not None
        # Снимок шире экрана кратно масштабу: тогда и место, и рисунок
        # считаются в пикселях экрана — так проще.
        pixel = picture.width / (396.0)
        region = picture.crop(
            (
                int(switch_box[0] * pixel),
                int(switch_box[1] * pixel),
                int(switch_box[2] * pixel),
                int(switch_box[3] * pixel),
            )
        ).convert("L")
        # У включённой полосы яркий кружок и светлая надпись: тёмных точек
        # на ней много и они не одной кучей.
        dark_share = float((np.asarray(region) < 120).astype(np.float32).mean())
        check(
            "полоса ИИ нарисована",
            dark_share > 0.04,
            round(dark_share, 4),
        )

        panel.update("recording")
        time.sleep(0.4)
        check("на записи «Готово» снова есть", panel._hit_stop is not None)
        check("на записи автоотправки нет", panel._hit_auto is None)
        check("на записи ИИ снова на всю ширину", not panel._bottom_ai_only)
    finally:
        panel.stop()
        time.sleep(0.4)


def _ui_wait(root, seconds: float) -> None:
    """Ждать `seconds` и дать окну отработать свои отложенные задачи.

    Спим в этом потоке и только потом зовём `update()`: отложенная задача
    панели «держим ещё» стоит на 0,9 с, и если спать прямо в потоке окна,
    `after` не отработает до нашего пробуждения. `update` же и выполняет
    накопившиеся задачи, и обновляет рисунок — в живом приложении его зовёт
    цикл окна сам.
    """
    time.sleep(seconds)
    done = threading.Event()

    def worker() -> None:
        try:
            root.update()
        finally:
            done.set()

    root.after(0, worker)
    done.wait(timeout=5.0)


def _window_image(window, root):
    """Снимок окна панели через PrintWindow: снимок экрана здесь врёт."""
    from PIL import Image

    result: dict = {}

    def worker() -> None:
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
        try:
            user32.PrintWindow(parent, mem_dc, 2)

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
            gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer, ctypes.byref(header), 0)
            result["image"] = Image.frombuffer(
                "RGBA", (width, height), buffer, "raw", "BGRA", 0, 1
            ).convert("RGB")
        finally:
            gdi32.DeleteObject(bitmap)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(parent, window_dc)

    done = threading.Event()

    def wrapper() -> None:
        try:
            worker()
        finally:
            done.set()

    root.after(0, wrapper)
    done.wait(timeout=10.0)
    return result["image"]


if __name__ == "__main__":
    # Поля хода — без окна; живая панель — со своим окном Tk.
    test_clear_stages_zeroes_every_bar()
    test_page_reports_empty_bars_after_clear()
    test_other_state_change_clears_bars()
    test_step_change_keeps_bars()
    test_panel_during_transcribing()
    print()
    if FAILURES:
        print(f"ПРОВАЛЕНО: {len(FAILURES)}")
        for name in FAILURES:
            print(f"  - {name}")
        raise SystemExit(1)
    print("Всё прошло.")
