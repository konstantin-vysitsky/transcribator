"""Панель: полосы хода начинают каждую диктовку с нуля.

Забыть сброс легко: `_render` рисует только то, что лежит в полях, и
заполненная полоса прошлой диктовки переезжает в новую.

Запуск: `.venv\\Scripts\\python.exe tests\\test_status_panel.py`

Кроме полей проверяется живая панель, собранная тем же порядком, что в
`dictation/main.py`: `reset_session()`, `update("recording")`, потом
распознавание. Что смотрим:

- часы записи идут: «Запись 2 сек» → «Запись 6 сек», подпись меняется;
- «Автоотправка» стоит у левого края нижней полосы и при записи, и на
  распознавании, ширина — по содержимому (не половина полосы), подпись не
  срезана, нажатие меняет `skip_auto_enter()`;
- ползунка «Обработка ИИ» на панели нет совсем (`_hit_ai = None`), а код
  обработки жив: `_on_toggle_ai`, `ai_state`, `_ai_text` работают;
- на распознавании видна полоса хода и мелкая подпись под ней, кадр
  обновляется сам, высота окна та же, что при записи, и окно не
  переставляется;
- полоса хода стоит на одной линии с крестиком и «Готово», подпись под ней
  не сидит вплотную, а лоток полосы светлее поля панели;
- черта над плашкой «Автоотправка» есть и при записи, и на распознавании;
- кружок записи стоит на середине строки без хвостов букв: хвост «р» больше
  не тянет его вниз, к нижней границе надписи.

Снимок панели на распознавании ложится в `tests/panel-transcribing.png`.
"""

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dictation.status_panel import (  # noqa: E402
    _DONE_W,
    _GAP,
    _TRACK_W,
    StatusPanel,
    _TkStatusPanel,
    mix,
)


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


def live_panel_path() -> None:
    """Живой путь панели: запись, распознавание, автоотправка, часы, полоса.

    Панель собирается и зовётся так же, как её собирает `dictation/main.py`:
    `reset_session()` (он сразу переводит панель в «запись»), затем
    `set_activity("recording")`, затем распознавание.
    """
    print("живой путь панели: запись и распознавание:")
    panel = StatusPanel(ai_enabled=False, ai_ready=True)
    root = panel._root
    window = panel._window
    assert root is not None and window is not None
    try:
        # --- запись ---------------------------------------------------------
        panel.reset_session()
        panel.update("recording")
        panel.flush()
        _wait_state(panel, "recording")
        started = panel.page_state()["duration"]
        print(f"       часы записи сразу после старта: {started:.2f} с")
        time.sleep(1.6)
        at_2 = panel.page_state()["duration"]
        caption_2 = panel._record_caption()
        print(f"       через 1,6 с: {at_2:.2f} с, подпись {caption_2!r}")
        check("часы записи идут на живом пути", at_2 > started + 1.0, (started, at_2))
        shot_2 = _window_image(window, root)
        record_size = _ui(root, lambda: (window.winfo_width(), window.winfo_height()))
        record_place = _ui(root, lambda: (window.winfo_rootx(), window.winfo_rooty(),
                                          window.winfo_width(), window.winfo_height()))
        # Снимок на второй секунде: на нём «Запись 2 сек».
        shot_2.save(Path(__file__).resolve().parent / "panel-record-2s.png")
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and panel.page_state()["duration"] < 5.6:
            time.sleep(0.1)
        at_6 = panel.page_state()["duration"]
        caption_6 = panel._record_caption()
        print(f"       у 6-й секунды: {at_6:.2f} с, подпись {caption_6!r}")
        check(
            "подпись записи выросла на живом пути",
            caption_2 != caption_6 and caption_6.endswith("сек"),
            (caption_2, caption_6),
        )
        # Снимок на шестой секунде: другой текст, чем на втором.
        shot_6 = _window_image(window, root)
        shot_6.save(Path(__file__).resolve().parent / "panel-record-6s.png")
        check(
            "снимки 2-й и 6-й секунды разные",
            shot_2.tobytes() != shot_6.tobytes(),
            "кадры совпали",
        )

        # --- «Автоотправка»: по содержимому, левый край на месте ----------
        lay_rec = panel._layout()
        auto_rec = panel._hit_auto
        texts_now = _texts(panel, root)
        text = next((t for t, _b in texts_now if "Авто" in t), "")
        text_box = next((b for t, b in texts_now if "Авто" in t), None)
        print(f"       плашка автоотправки на записи: {auto_rec}, подпись {text!r} {text_box}")
        check("плашка автоотправки на записи есть", auto_rec is not None, auto_rec)
        check(
            "плашка начинается с левого поля панели",
            auto_rec is not None and auto_rec[0] == lay_rec["pad_x"],
            auto_rec,
        )
        if auto_rec is not None and text_box is not None:
            spec = panel._spec(1)
            text_w = text_box[2] - text_box[0]
            by_content = (spec * 6 + panel._spec(_TRACK_W) + spec * 7
                          + text_w + spec * 8)
            half = (lay_rec["content_w"] - spec * 8) // 2
            print(f"       ширина плашки {auto_rec[2] - auto_rec[0]} при содержимом "
                  f"{by_content}, половина полосы {half}, подпись {text_w}")
            check(
                "плашка по ширине содержимого, а не половина полосы",
                abs((auto_rec[2] - auto_rec[0]) - by_content) <= 2
                and (auto_rec[2] - auto_rec[0]) < half,
                (auto_rec, by_content, half),
            )
            check(
                "отступы в плашке: слева 6, справа 6–10",
                text_box[0] - auto_rec[0] == spec * 6 + panel._spec(_TRACK_W) + spec * 7
                and 6 <= auto_rec[2] - text_box[2] <= 10,
                (auto_rec, text_box),
            )
        else:
            check("плашка по ширине содержимого, а не половина полосы", False, (auto_rec, text_box))
            check("отступы в плашке: слева 6, справа 6–10", False, (auto_rec, text_box))
        check(
            "подпись «Автоотправка» не срезана краем плашки",
            text == "Автоотправка" and text_box is not None
            and text_box[0] >= auto_rec[0] and text_box[2] <= auto_rec[2],
            (text, text_box, auto_rec),
        )
        check("ползунка ИИ на панели нет", panel._hit_ai is None, panel._hit_ai)
        check("надписи про ИИ на записи нет", not any("ИИ" in t for t, _b in texts_now),
              [t for t, _b in texts_now])

        # --- кружок и надпись: середина строки без хвостов -------------------
        dot_box, texts_frame = _ui(root, lambda: (panel._dot_box, list(panel._texts)))
        title_box = next((b for t, b in texts_frame if t == "Запись — говорите"), None)
        title_mid = None if title_box is None else (title_box[1] + title_box[3]) / 2
        dot_mid = None if dot_box is None else (dot_box[1] + dot_box[3]) / 2
        # Середина строки — та же, на которой стоят буквы: середина полосы
        # хода по раскладке (при записи она не рисуется, но линия та же).
        line_mid = lay_rec["progress_top"] + lay_rec["progress_h"] / 2
        print(f"       середина строки y={line_mid}, кружка y={dot_mid}, "
              f"границы букв {title_box} (середина {title_mid})")
        check(
            "кружок стоит на середине строки без хвостов букв",
            dot_mid is not None and abs(dot_mid - line_mid) <= 0.5,
            (dot_box, line_mid),
        )
        check(
            "хвост «р» больше не тянет кружок вниз",
            dot_mid is not None and title_mid is not None
            and 1.5 <= title_mid - dot_mid <= 2.5,
            (title_mid, dot_mid),
        )

        # --- нажатие на плашку при записи -----------------------------------
        def press(box) -> None:
            """Нажатие по месту плашки, как живой клик мышью."""

            class _Event:
                widget = panel._label
                state = 0
                x = (box[0] + box[2]) // 2
                y = (box[1] + box[3]) // 2
                x_root = x
                y_root = y

            panel._on_mouse_down(_Event())

        was = panel.skip_auto_enter()
        turned = was
        off_progress = panel._auto_enter_btn.progress
        if auto_rec is not None:
            press(auto_rec)
            time.sleep(0.35)
            turned = panel.skip_auto_enter()
        check("нажатие на автоотправку при записи сработало", turned is not was, (was, turned))
        if auto_rec is not None:
            off_progress = panel._auto_enter_btn.progress
            press(auto_rec)
            time.sleep(0.35)
        check(
            "повторное нажатие возвращает автоотправку",
            panel.skip_auto_enter() is was and panel._auto_enter_btn.progress > 0.9,
            (panel.skip_auto_enter(), off_progress, panel._auto_enter_btn.progress),
        )

        # --- распознавание --------------------------------------------------
        panel.update("transcribing", "3 сек · ~7 сек осталось", 0.1)
        _wait_state(panel, "transcribing")
        time.sleep(0.4)
        lay = panel._layout()
        auto_work = panel._hit_auto
        auto_w = auto_rec[2] - auto_rec[0] if auto_rec is not None else 0
        expected_work = (lay["pad_x"], lay["switch_top"],
                         lay["pad_x"] + auto_w, lay["switch_top"] + lay["switch_h"])
        print(f"       плашка автоотправки на распознавании: {auto_work}, ожидалось {expected_work}")
        check("«Готово» на распознавании убрано", panel._hit_stop is None, panel._hit_stop)
        check("плашка автоотправки осталась на распознавании", auto_work == expected_work,
              (auto_work, expected_work))
        check("на распознавании ИИ на панели нет", panel._hit_ai is None, panel._hit_ai)

        # Тумблер видно: выключенная плашка темнее включённой.
        was = panel.skip_auto_enter()
        if auto_work is not None:
            bright_on = _region_light(_window_image(window, root), auto_work)
            press(auto_work)
            time.sleep(0.35)
            bright_off = _region_light(_window_image(window, root), panel._hit_auto)
            print(f"       светлых точек в плашке: включённая {bright_on:.3f}, "
                  f"выключенная {bright_off:.3f}")
        else:
            bright_on = bright_off = 0.0
        check("автоотправку можно переключить на распознавании",
              panel.skip_auto_enter() is not was, (was, panel.skip_auto_enter()))
        check("тумблер на распознавании видно", abs(bright_on - bright_off) > 0.05,
              (round(bright_on, 4), round(bright_off, 4)))
        if auto_work is not None:
            press(auto_work)
            time.sleep(0.35)

        # --- полоса хода и подпись ------------------------------------------
        bar_top, bar_h = lay["progress_top"], lay["progress_h"]
        bar_bottom = bar_top + bar_h
        bar_y = bar_top + bar_h // 2
        row_top, row_h = lay["status_top"], lay["status_h"]
        row_bottom = row_top + row_h
        frame = _window_image(window, root)
        point = frame.getpixel((lay["pad_x"] + 30, bar_y))
        print(f"       точка полосы хода ({lay['pad_x'] + 30}, {bar_y}): {point}, "
              f"полоса {bar_top}..{bar_bottom}, строка {row_top}..{row_bottom}, "
              f"подпись с {lay['detail_top']}")
        check("на распознавании видна полоса хода", point[2] - point[0] > 40, point)
        # Полоса стоит на линии кнопок: её середина — середина крестика. Это
        # одно и то же место при записи, на распознавании и при обработке.
        abort = panel._hit_abort
        abort_mid = None if abort is None else (abort[1] + abort[3]) / 2
        bar_mid = bar_top + bar_h / 2
        rec_mid = lay_rec["progress_top"] + lay_rec["progress_h"] / 2
        print(f"       середина полосы на работе {bar_mid}, на записи {rec_mid}, "
              f"крестика {abort_mid}, полоса {bar_top}..{bar_bottom}")
        check(
            "полоса стоит на одной линии с крестиком",
            abort_mid is not None and abs(bar_mid - abort_mid) <= 0.5,
            (bar_mid, abort_mid),
        )
        check(
            "полоса на одном и том же месте при записи и на распознавании",
            abs(bar_mid - rec_mid) <= 0.5 and bar_top == lay_rec["progress_top"],
            (lay_rec["progress_top"], bar_top),
        )
        abort_x = panel._hit_abort[0] if panel._hit_abort is not None else 0
        bar_right = abort_x - panel._spec(_GAP) - panel._spec(_DONE_W)
        trough = frame.getpixel((bar_right - panel._spec(18), bar_y))
        field = frame.getpixel((bar_right + panel._spec(12), bar_y))
        expected = _rgb(mix(str(panel.palette["bar_bg"]), str(panel.palette["border"]), 0.8))
        print(f"       лоток {trough}, поле панели {field}, ожидалось {expected}")
        check(
            "лоток полосы — смешение bar_bg и border на 0,8",
            all(abs(a - b) <= 3 for a, b in zip(trough, expected)),
            (trough, expected),
        )
        check(
            "лоток заметно светлее поля панели",
            _luma(trough) - _luma(field) >= 15,
            (trough, field),
        )
        caption = next(((t, b) for t, b in _texts(panel, root) if "сек" in t), None)
        check(
            "мелкая подпись стоит под полосой",
            caption is not None and caption[1][1] >= bar_bottom,
            (caption, bar_bottom),
        )
        check(
            "подпись хода не сидит вплотную к полосе",
            caption is not None and caption[1][1] - bar_bottom >= 2,
            (caption, bar_bottom),
        )
        # Кадры идут сами: панель не ждёт вестей о ходе.
        frames_before = panel._pulse_frames
        time.sleep(0.5)
        check("на распознавании кадры идут сами", panel._pulse_frames > frames_before,
              (frames_before, panel._pulse_frames))

        # --- высота окна: одна на записи, распознавании и обработке ---------
        work_size = _ui(root, lambda: (window.winfo_width(), window.winfo_height()))
        work_place = _ui(root, lambda: (window.winfo_rootx(), window.winfo_rooty(),
                                        window.winfo_width(), window.winfo_height()))
        print(f"       окно на записи {record_place}, на распознавании {work_place}, "
              f"раскладка {lay['bottom']}")
        check("высота окна на записи как в раскладке", record_size[1] == lay_rec["bottom"],
              (record_size, lay_rec["bottom"]))
        check("высота окна на распознавании как в раскладке", work_size[1] == lay["bottom"],
              (work_size, lay["bottom"]))
        check("высота окна одна на записи и на распознавании",
              work_size[1] == record_size[1],
              (record_size, work_size))
        # Крестик в панели стоит на том же месте от её верха: окно при показе
        # может поправиться (его ставит правый нижний угол рабочего поля), но
        # внутри панели ничего не переезжает.
        record_abort = panel._hit_abort
        record_top = record_place[1]
        work_abort = abort
        work_top = work_place[1]
        record_inside = None if record_abort is None else (
            record_abort[0], record_abort[1] - record_top,
            record_abort[2], record_abort[3] - record_top)
        work_inside = None if work_abort is None else (
            work_abort[0], work_abort[1] - work_top,
            work_abort[2], work_abort[3] - work_top)
        print(f"       крестик в панели: на записи {record_inside}, "
              f"на распознавании {work_inside}")
        check("крестик стоит на одном месте в панели",
              record_inside is not None and record_inside == work_inside,
              (record_inside, work_inside))
        # Черта над плашкой есть и на распознавании: раньше она была только
        # при записи.
        print(f"       черта: на записи {lay_rec['divider_on']} y={lay_rec['divider_y']}, "
              f"на распознавании {lay['divider_on']} y={lay['divider_y']}")
        check(
            "черта есть и на распознавании, и на том же месте",
            lay["divider_on"] == 1 and lay["divider_y"] == lay_rec["divider_y"],
            (lay_rec["divider_on"], lay["divider_y"]),
        )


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

        # --- код обработки жив ----------------------------------------------
        toggles: list[bool] = []
        panel._notify_toggle_ai = toggles.append
        was_ai = panel.ai_enabled()
        panel._on_toggle_ai()
        check(
            "код обработки жив: ползунок меняет состояние",
            panel.ai_enabled() is not was_ai and toggles == [panel.ai_enabled()],
            (was_ai, panel.ai_enabled(), toggles),
        )
        panel._on_toggle_ai()
        panel.set_ai_error("ключ отклонён")
        check("код обработки жив: надпись про ошибку", "ошибка" in panel._ai_text(), panel._ai_text())
        panel.set_ai_error(None)
        panel.set_ai_ready(False)
        check("код обработки жив: «ИИ не настроен»", panel._ai_text() == "ИИ не настроен",
              panel._ai_text())
        panel.set_ai_ready(True)
        check("плашки ИИ по-прежнему нет", panel._hit_ai is None, panel._hit_ai)

        # --- снимок окна на распознавании ------------------------------------
        picture = _window_image(window, root)
        path = Path(__file__).resolve().parent / "panel-transcribing.png"
        picture.save(path)
        print(f"       снимок: {path}")
        texts = [text for text, _box in _texts(panel, root)]
        check(
            "«Готово» и «Говорите…» на распознавании не нарисованы",
            not any(("Готово" in text) or ("говорите" in text) for text in texts),
            texts,
        )
        check("подпись хода нарисована", any("сек" in text for text in texts), texts)

        # --- снова запись: всё на своих местах -------------------------------
        panel.update("recording")
        _wait_state(panel, "recording")
        # Читаем через очередь окна: состояние меняется в начале вести, а
        # области нажатий и рисунок — в конце той же вести. Снаружи легко
        # поймать середину и увидеть области прошлого состояния.
        live = _ui(root, lambda: (panel._hit_stop, panel._hit_auto,
                                  panel._layout()["switch_top"]))
        hit_stop, hit_auto, switch_top = live if live is not None else (None, None, 0)
        print(f"       после возврата в запись: «Готово» {hit_stop is not None}, "
              f"плашка {hit_auto}, верх полосы {switch_top}")
        check("на записи «Готово» снова есть", hit_stop is not None)
        check("на записи автоотправка снова на месте",
              hit_auto is not None and hit_auto[1] == switch_top,
              hit_auto)
        check("на записи ИИ на панели по-прежнему нет", panel._hit_ai is None)


    finally:
        panel.stop()
        time.sleep(0.4)
def _ui(root, action):
    """Выполнить разговор с Tk в потоке панели и дождаться ответа."""
    done = threading.Event()
    box: dict = {}

    def wrapper() -> None:
        try:
            box["value"] = action()
        finally:
            done.set()

    root.after(0, wrapper)
    done.wait(timeout=10.0)
    return box.get("value")


def _texts(panel: StatusPanel, root) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Надписи последнего кадра, прочитанные в потоке панели.

    Читать _texts снаружи — гонка: панель рисует кадр за кадром, и список
    успевает поймать середину рисунка. Тогда проверка видит то не все
    надписи, то пустоту.
    """
    return _ui(root, lambda: list(panel._texts)) or []


def _wait_state(panel: StatusPanel, state: str, timeout: float = 8.0) -> None:
    """Дождаться, пока панель встанет в нужное состояние (оно идёт через очередь Tk)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if panel._state == state and panel._window_shown:
            return
        time.sleep(0.05)


def _region_light(picture, box) -> float:
    """Доля светлых точек в куске снимка: по ней видно, включена плашка или нет."""
    region = picture.crop((box[0], box[1], box[2], box[3])).convert("L")
    return float((np.asarray(region) > 90).astype(np.float32).mean())


def _rgb(color: str) -> tuple[int, int, int]:
    """Цвет «#rrggbb» тремя числами: с ним сравниваются точки кадра."""
    value = str(color).lstrip("#")
    return tuple(int(value[index:index + 2], 16) for index in (0, 2, 4))


def _luma(color) -> float:
    """Светлость точки: по ней видно, насколько лоток светлее поля."""
    return 0.2126 * color[0] + 0.7152 * color[1] + 0.0722 * color[2]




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


def test_live_panel_in_own_process() -> None:
    """Живая панель проверяется отдельным процессом.

    В процессе `pytest` панель поднять нельзя: панель живёт в главном потоке
    без цикла окон, а убрать разговор с Tcl в конце некому — процесс падает
    на «Tcl_AsyncDelete: async handler deleted by the wrong thread» уже после
    проверок, и итог теряется. Поэтому этот же файл запускается как отдельная
    программа (так же проверяются панели в `check_ui.py`), а здесь смотрится
    только её код возврата.
    """
    import os as _os  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    env = dict(_os.environ, PYTHONIOENCODING="utf-8")
    result = subprocess.run(
        [sys.executable, "-u", str(Path(__file__).resolve())],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, timeout=300,
    )
    print(result.stdout[-4000:])
    assert result.returncode == 0, (
        f"код {result.returncode}\n{result.stdout[-4000:]}\n{result.stderr[-3000:]}"
    )


if __name__ == "__main__":
    # Поля хода — без окна; живая панель — со своим окном Tk.
    test_clear_stages_zeroes_every_bar()
    test_page_reports_empty_bars_after_clear()
    test_other_state_change_clears_bars()
    test_step_change_keeps_bars()
    live_panel_path()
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
    # сказать, уже сказано (так же выходит `check_panel_paint`).
    import os  # noqa: PLC0415

    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
