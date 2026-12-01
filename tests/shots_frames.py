"""Кадры панели по состояниям, снятые из окна: снимок, размер, места надписей.

Запуск в отдельном процессе:

    .venv\\Scripts\\python.exe tests\\shots_frames.py <папка> [увеличение]

Панель строится в главном потоке процесса: окно Tk, заведённое рабочим
потоком, на этой машине не живёт («Calling Tcl from different apartment»).
Кадр берётся из рисунка, который панель держит в окне (`_frame_image`):
снимок экрана отдаёт на этой машине пустоту, а рисунок — ровно то, что ушло
в окно. Снимок плотный: окно плотное, и рисунок сплющивается на его поле так
же, как это делает сама панель.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import dictation.status_panel as panel_module  # noqa: E402

STATES = (
    "запись",
    "распознавание",
    "распознавание-длинно",
    "обработка",
    "обработка-готово",
    "отмена",
    "готово",
    "ии-не-настроен",
)


def prepare(panel, name: str) -> None:
    if name == "запись":
        panel._apply_update("recording")
    elif name == "распознавание":
        panel._apply_update("transcribing", "распознаю… 12 сек · ~8 сек осталось", 0.42)
    elif name == "распознавание-длинно":
        panel._apply_update("transcribing", "распознаю… 189 сек · ~30 осталось", 0.97)
    elif name == "обработка":
        panel._apply_update("transcribing", "распознаю… 6 сек", 1.0)
        panel._apply_update("processing", "жду ответа модели…")
    elif name in ("обработка-готово", "обработка-ошибка"):
        panel._apply_update("transcribing", "распознаю… 6 сек", 1.0)
        panel._apply_update("processing", "жду ответа модели…")
        panel._ai_progress = 1.0
        panel._ai_shown = 1.0
        panel.set_ai_finished(recovered=name == "обработка-готово")
    elif name == "готово":
        panel._apply_update("transcribing", "распознаю… 6 сек", 1.0)
        panel._mark_now()
    elif name == "отмена":
        panel._apply_update("transcribing", "распознаю… 30 сек · ~20 сек осталось", 0.6)
        panel._on_abort_click()
    elif name == "ии-не-настроен":
        panel.set_ai_ready(False)
        panel._apply_update("recording")
    else:
        raise SystemExit(f"нет такого состояния: {name}")


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "tests/_frames")
    zoom = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    out.mkdir(parents=True, exist_ok=True)
    panel = panel_module.StatusPanel(ai_enabled=True, ai_ready=True)
    window = panel._window
    if window is None:
        print("панель не поднялась", flush=True)
        return 1
    print("окно", panel._size, "масштаб", panel._scale, flush=True)
    for name in STATES:
        prepare(panel, name)
        # Панель подтягивает полосу к доле шагом хода, а шаг ходит по своему
        # таймеру. Даём ей время дойти: так на снимке полоса того же вида,
        # что видел бы человек.
        if name in ("распознавание", "распознавание-длинно", "обработка", "отмена"):
            time.sleep(0.6)
        panel._render()
        frame = panel._frame_image
        if frame is None:
            print(f"{name}: кадра нет", flush=True)
            continue
        solid = frame.convert("RGB")
        if frame.mode == "RGBA":
            solid = Image.new("RGB", frame.size, panel._window_color())
            solid.paste(frame.convert("RGB"), (0, 0), frame)
        solid.resize((solid.width * zoom, solid.height * zoom), Image.LANCZOS).save(
            out / f"{name}.png")
        lay = panel._layout()
        print(f"{name}: кадр {frame.size}, окно {window.winfo_width()}x{window.winfo_height()}, "
              f"место {panel._shown_box}, полоса {lay['progress_top']}.."
              f"{lay['progress_top'] + lay['progress_h']}", flush=True)
        for text, box in panel._texts:
            print(f"    подпись {text!r} {box}", flush=True)
        if panel._dot_box is not None:
            print(f"    кружок {panel._dot_box}", flush=True)
    print(f"снимки: {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
