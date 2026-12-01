"""Вёрстка панели: надписи на своих местах, высота одна, край окна на экране.

Проверка берёт места надписей прямо у панели — там, где они легли на рисунок,
— и ищет то, чего на глаз не поймать: буквы вылезли за окно, легли на соседнюю
надпись или на полосу хода. Ещё мерится окно: высота одна во всех состояниях,
нижний край не уходит под панель задач.

    .venv\\Scripts\\python.exe tests\\check_layout.py

Вторая живая панель в одном процессе Tk не поднимается, поэтому это отдельный
запуск от `test_status_panel.py`.
"""
from __future__ import annotations

import sys
import threading
import tkinter as tk
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dictation.status_panel import StatusPanel  # noqa: E402

FAILURES: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f" {detail}"))
    if not ok:
        FAILURES.append(name)


def _overlap(box: tuple[int, int, int, int], other: tuple[int, int, int, int]) -> bool:
    """Пересекаются ли два места на рисунке. Общая клетка края не считается."""
    return not (
        box[2] <= other[0] or other[2] <= box[0]
        or box[3] <= other[1] or other[3] <= box[1]
    )


def _read_texts(panel) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Прочитать список надписей последнего кадра в потоке панели.

    Панель рисует кадр за кадром в своём потоке, и читать `_texts` снаружи —
    гонка: список успевает поймать середину рисунка, и проверка видит то
    надписи прошлого кадра, то пустоту посреди нового. Поэтому чтение идёт
    через очередь Tk: там рисунок не идёт.
    """
    root = panel._root
    if root is None:
        return list(panel._texts)
    done = threading.Event()
    box: dict = {}

    def wrapper() -> None:
        try:
            box["texts"] = list(panel._texts)
        finally:
            done.set()

    root.after(0, wrapper)
    done.wait(timeout=5.0)
    return box.get("texts", [])


def _apply(panel, name: str) -> None:
    """Собрать состояние панели так, как его собирает приложение."""
    if name == "запись":
        panel._apply_update("recording")
    elif name == "распознавание":
        panel._apply_update("transcribing", "распознаю… 12 сек · ~8 сек осталось", 0.42)
    elif name == "распознавание с длинной подписью":
        panel._apply_update("transcribing", "распознаю… 189 сек · ~30 осталось", 0.97)
    elif name == "обработка":
        panel._apply_update("transcribing", "распознаю… 6 сек", 1.0)
        panel._apply_update("processing", "жду ответа модели…")
    elif name == "готово":
        panel._apply_update("transcribing", "распознаю… 6 сек", 1.0)
        panel._mark_now()
    elif name == "отмена":
        panel._apply_update("transcribing", "распознаю… 30 сек · ~20 сек осталось", 0.6)
    elif name == "ИИ не настроен":
        panel.set_ai_ready(False)
        panel._apply_update("recording")


# Порядок важен: каждое состояние ставится после того, что было до него, как
# у идущей диктовки.
STATES = (
    "запись",
    "распознавание",
    "распознавание с длинной подписью",
    "обработка",
    "готово",
    "отмена",
    "ИИ не настроен",
)


def _edge_marks(panel) -> list[str]:
    """Что стоит у самой кромки панели: там рисунок обрезан краем.

    Проверка геометрии ловит надписи, чьё место вышло за окно. А конец
    рисунка рубится по кромке молча: панель рисуется крупнее и уменьшается,
    а последняя клетка края уходит за окно. Поэтому у кромки смотрим сами
    точки рисунка: на поле панели их быть не должно, а если они есть — это
    обрезанная буква.

    Берутся только точки у самой кромки: у панели по краю кромка и мягкий
    край картинки, они законны.
    """
    frame = getattr(panel, "_frame_image", None)
    if frame is None:
        return []
    image = frame.convert("RGB")
    width, height = image.size
    field = image.getpixel((width // 2, max(1, height // 2)))
    # Поле панели берём у самого верха по центру: там пусто в любом состоянии.
    field = image.getpixel((width - 6, 3))
    edge = 2
    marks: list[str] = []
    for y in range(4, height - 4):
        spot = image.getpixel((width - 1, y))
        if sum(abs(a - b) for a, b in zip(spot, field)) > 30:
            marks.append(f"правая кромка, строка {y}: {spot} вместо поля {field}")
    for x in range(4, width - 4):
        spot = image.getpixel((x, height - 1))
        if sum(abs(a - b) for a, b in zip(spot, field)) > 30:
            marks.append(f"нижняя кромка, столбец {x}: {spot} вместо поля {field}")
    if edge:
        pass
    return marks


# --- саботаж: ломаем вёрстку нарочно и смотрим, что проверка это ловит ---
#
# Каждая ошибка, которую проверка должна поймать, проживается как в жизни:
# панель собирается заново, и в ней на один вызов подменено поведение. Так
# видно, что проверка видит сломанное, а не просто всё проходит.


def _broken_overlap(panel) -> None:
    """Подпись хода кладём на середину полосы: буквы наезжают на неё."""
    original = panel._draw_status_progress

    def broken(d, lay, *args, **kwargs):
        original(d, lay, *args, **kwargs)
        if getattr(panel, "_caption_text", ""):
            panel._caption_at = (panel._caption_at[0],
                                 lay["progress_top"] + lay["progress_h"] // 2)

    panel._draw_status_progress = broken


def _broken_height(panel) -> None:
    """Строка состояния на распознавании выше, чем при записи: окно растёт.

    Так и было до правки: при распознавании в строке состояния появлялась
    полоса и подпись под ней, строка становилась выше, и окно тянулось за
    ней — оно прыгало вниз. Здесь то же самое повторяется нарочно: строка
    состояния на распознавании выше на две точки.
    """
    original = panel._layout

    def broken() -> dict[str, int]:
        lay = original()
        if panel._state in ("transcribing", "processing"):
            lay = dict(lay)
            lay["status_h"] += 2
            lay["bottom"] += 2
        return lay

    panel._layout = broken


def _broken_bottom(panel) -> None:
    """Окно ставится ниже рабочего поля: низ панели уходит под панель задач.

    Так и было в деле: место окна считали по всему экрану, и низ панели со
    слайдером прятался под панелью задач. Здесь окно при своём показе
    ставится на двадцать точек ниже рабочего поля — так, как его поставил бы
    старый расчёт.
    """
    original = panel._present

    def broken() -> None:
        original()
        work = panel._work_area()
        width, height = panel._size
        bottom = (work[3] if work else 800) + 20
        left = panel._shown_box[0] if panel._shown_box else 868
        panel._window.geometry(f"{width}x{height}+{left}+{bottom - height}")
        panel._shown_box = (left, bottom - height, left + width, bottom)

    panel._present = broken


def _broken_caption(panel) -> None:
    """Подпись хода не ужимается: длинная уходит за правый край окна.

    Так было в деле: подпись не ужималась по словам и выходила за панель, где
    её рубил край рисунка.
    """
    def broken(face, text, max_width):
        return text

    panel._fit = broken
    original_render = panel._render_inner

    def render_inner() -> None:
        # Подпись длиннее любого места вместо настоящей: без ужима она уходит
        # за правый край окна — ровно то, что было в деле.
        if panel._state in ("transcribing", "processing"):
            panel._detail = ("распознаю… сто восемьдесят девять секунд осталось "
                             "ещё немного времени")
        original_render()

    panel._render_inner = render_inner


SABOTAGE = (
    ("надпись лежит на полосе", "подпись хода на полосе", _broken_overlap),
    ("другая высота на распознавании", "разные высоты окон", _broken_height),
    ("окно ушло под панель задач", "нижний край окна под", _broken_bottom),
    ("подпись хода вылезла за окно", "вышла за окно", _broken_caption),
)


def sabotage(only: str = "") -> int:
    """Прогнать проверки на нарочно сломанной вёрстке: каждая должна словить.

    `only` — прогнать один саботаж по началу его названия: по одному в своём
    запуске. Панель без своего потока держит окно до конца запуска, и второй
    окно в том же процессе уже не заводит.
    """
    cases = [case for case in SABOTAGE if not only or case[0].startswith(only)]
    good = 0
    for title, wanted, breaker in cases:
        problems = _run_layout(breaker)
        caught = any(wanted in problem for problem in problems)
        print(f"  {'ок   ' if caught else 'ПЛОХО'} саботаж «{title}»: "
              f"{'поймано' if caught else 'НЕ поймано'}", flush=True)
        for problem in problems[:3]:
            print(f"       {problem}", flush=True)
        good += 1 if caught else 0
    print(f"\nпоймано саботажей: {good} из {len(cases)}")
    return 0 if good == len(cases) else 1


def _run_layout(breaker) -> list[str]:
    """Все провалы проверки вёрстки на панели, испорченной `breaker`.

    Панель собирается своя: испорченные подмены одного прохода не должны
    переходить в следующий.
    """
    panel = StatusPanel(ai_enabled=True, ai_ready=True)
    problems: list[str] = []
    print(f"       панель собрана: {panel._window is not None}", flush=True)
    try:
        breaker(panel)
        sizes: dict[str, tuple[int, int]] = {}
        for name in STATES:
            _apply(panel, name)
            time.sleep(0.2)
            panel._render()
            time.sleep(0.1)
            sizes[name] = (panel._size[0], panel._size[1])
            print(f"       {name}: рисунок {panel._size}, окно "
                  f"{panel._window.winfo_width()}x{panel._window.winfo_height()}", flush=True)
        if len({size[1] for size in sizes.values()}) != 1:
            problems.append("разные высоты окон: " + repr(sizes))
        work = panel._work_area()
        shown = panel._shown_box
        print(f"       рабочее поле {work}, место окна {shown}", flush=True)
        if shown is not None and work is not None and shown[3] > work[3]:
            problems.append(f"нижний край окна под панелью задач: {shown} при {work}")
        # И в каждом состоянии заново: окно, на ходу переставленное вниз (его
        # так и ставил старый расчёт места), при следующем показе должно
        # вернуться в рабочее поле.
        out_of_field: list[str] = []
        for name in ("запись", "распознавание", "готово"):
            panel._apply_update("idle")
            _apply(panel, name)
            panel._render()
            if work is not None:
                left, top, right, bottom = panel._shown_box or (0, 0, 0, 0)
                if bottom > work[3]:
                    out_of_field.append(f"{name}: низ {bottom} при рабочем поле до {work[3]}")
        if out_of_field:
            problems.append("нижний край окна под панелью задач: " + "; ".join(out_of_field))
        width = max(size[0] for size in sizes.values())
        height = max(size[1] for size in sizes.values())
        for name in STATES:
            panel._apply_update("idle")
            for step in STATES[: STATES.index(name) + 1]:
                _apply(panel, step)
            panel._render()
            time.sleep(0.05)
            texts = _read_texts(panel)
            for index, (text, box) in enumerate(texts):
                if box[0] < 0 or box[1] < 0 or box[2] > width or box[3] > height:
                    problems.append(f"{name}: «{text}» вышла за окно {box} при {width}x{height}")
                for other_text, other in texts[index + 1:]:
                    if _overlap(box, other):
                        problems.append(f"{name}: «{text}» наехала на «{other_text}»")
            lay = panel._layout()
            bar_bottom = lay["progress_top"] + lay["progress_h"]
            caption = next((box for text, box in texts if text.startswith(("распознаю", "жду"))),
                           None)
            if caption is not None and caption[1] < bar_bottom:
                problems.append(f"{name}: подпись хода на полосе: {caption} при полосе до "
                                f"{bar_bottom}")
    finally:
        panel.stop()
        time.sleep(0.3)
    return problems


def main(argv: list[str] | None = None) -> int:
    # Если своего окна Tk в процессе нет, заводим его здесь: панель живёт в
    # главном потоке (Tk не даёт окна рабочему потоку этой машины).
    try:
        tk._default_root = None  # noqa: SLF001
    except AttributeError:
        pass
    if "--саботаж" in sys.argv:
        return sabotage()
    panel = StatusPanel(ai_enabled=True, ai_ready=True)
    root = panel._root
    assert root is not None
    sizes: dict[str, tuple[int, int]] = {}
    try:
        print("состояния:", flush=True)
        for name in STATES:
            _apply(panel, name)
            panel._render()
            time.sleep(0.12)
            sizes[name] = (int(panel._window.winfo_width()), int(panel._window.winfo_height()))
            print(f"  {name}: {sizes[name]}", flush=True)
        # Границы — у самого окна, а не у макета: масштаб системы бывает
        # кратен не единице, и окно выходит шире макета на эту долю.
        width = max(size[0] for size in sizes.values())
        height = max(size[1] for size in sizes.values())
        print(f"размеры окна по состояниям: {sizes}")

        heights = sorted({size[1] for size in sizes.values()})
        check("высота окна одна во всех состояниях", len(heights) == 1, heights)
        check(
            "высота при записи равна высоте при распознавании",
            sizes["запись"][1] == sizes["распознавание"][1],
            (sizes["запись"], sizes["распознавание"]),
        )

        work = panel._work_area()
        shown = panel._shown_box
        check("место окна известно", shown is not None, shown)
        if shown is not None and work is not None:
            left, top, right, bottom = shown
            check(
                "нижний край окна в рабочей области",
                bottom <= work[3] and left >= work[0] and right <= work[2],
                (shown, work),
            )
            print(f"       окно {shown}, рабочая область {work}")

        problems: list[str] = []
        for name in STATES:
            # Каждое состояние ставится от чистого листа: панель в простое, а
            # потом те же зовы, что идут в жизни.
            panel._apply_update("idle")
            for step in STATES[: STATES.index(name) + 1]:
                _apply(panel, step)
            panel._render()
            time.sleep(0.1)
            texts = _read_texts(panel)
            if not texts:
                problems.append(f"{name}: не нашлось ни одной надписи")
                continue
            print(f"       {name}: " + "; ".join(f"«{text}» {box}" for text, box in texts),
                  flush=True)
            for text, box in texts:
                if box[0] < 0 or box[1] < 0 or box[2] > width or box[3] > height:
                    problems.append(f"{name}: «{text}» вышла за окно {box} при {width}x{height}")
            for index, (text, box) in enumerate(texts):
                for other_text, other in texts[index + 1:]:
                    if _overlap(box, other):
                        problems.append(f"{name}: «{text}» наехала на «{other_text}»")
            if panel._dot_box is not None:
                for text, box in texts:
                    if _overlap(panel._dot_box, box):
                        problems.append(f"{name}: кружок записи наехал на «{text}»")
        check("надписи не перекрываются и не выходят за окно", not problems, "")
        for problem in problems[:8]:
            print(f"       {problem}")

        # Отдельно то, что было сломано: подпись хода лежит ниже полосы, а не
        # на ней, и видна целиком.
        panel._apply_update("idle")
        _apply(panel, "распознавание")
        panel._render()
        lay = panel._layout()
        bar_bottom = lay["progress_top"] + lay["progress_h"]
        caption = next((box for text, box in panel._texts if text.startswith("распознаю")), None)
        print(f"       полоса до {bar_bottom}, подпись {caption}")
        check(
            "подпись хода ниже полосы, а не на ней",
            caption is not None and caption[1] >= bar_bottom,
            (caption, bar_bottom),
        )
        check(
            "подпись хода целиком видна",
            caption is not None and caption[3] <= sizes["распознавание"][1],
            caption,
        )
        check(
            "подпись хода не срезана справа",
            caption is not None and caption[2] <= width,
            caption,
        )
        # И глазами по точкам: у самой кромки панели не должно быть букв.
        # Панель сперва в записи: там по краю только кромка корпуса.
        panel._apply_update("idle")
        _apply(panel, "запись")
        panel._render()
        marks_record = _edge_marks(panel)
        print(f"       запись: точек у кромки {len(marks_record)}")
        _apply(panel, "распознавание")
        panel._render()
        marks = _edge_marks(panel)
        print(f"       точек у кромки: {len(marks)} {marks[:4]}")
        check(
            "у кромки панели нет обрезанных букв",
            len(marks) <= len(marks_record),
            marks[:4],
        )
    finally:
        panel.stop()
        time.sleep(0.4)

    print()
    if FAILURES:
        print(f"ПРОВАЛЕНО: {len(FAILURES)}")
        for name in FAILURES:
            print(f"  - {name}")
        return 1
    print("Всё прошло.")
    return 0


if __name__ == "__main__":
    try:
        tk._default_root = None  # noqa: SLF001 — своё главное окно Tk
    except AttributeError:
        pass
    if "--саботаж" in sys.argv:
        index = sys.argv.index("--саботаж")
        only = sys.argv[index + 1] if len(sys.argv) > index + 1 else ""
        raise SystemExit(sabotage(only))
    raise SystemExit(main())
