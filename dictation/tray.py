from __future__ import annotations

import ctypes
import sys
import threading
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import pyperclip
import pystray
from PIL import Image

from dictation import autostart, config, panel_style
from dictation.prompt import load_prompt, save_prompt
from dictation.prompt_editor import PromptEditor
from dictation.recorder import input_devices
from dictation.status_panel import PAGE_STYLES, StatusPanel
from dictation.tray_icon import make_icon

ActivityState = Literal["idle", "recording", "transcribing", "processing"]
_HISTORY_SIZE = 3
_PREVIEW_LEN = 48
# Выбор модели распознавания. Подпись -> значение в config.json. В меню
# одна рабочая модель — GigaAM: она распознаёт запись после остановки и
# успевает за речью на этом процессоре. Потоковые модели из меню убраны:
# диктовку по ходу речи человек не использует, а T-one и Zipformer-small
# ещё и удалены с диска. Код их помнит (см. _HIDDEN_MODEL_LABELS): выбор,
# оставшийся в настройках с прежних времён, не теряется.
_STREAM_LABELS = {
    "GigaAM": "gigaam",
}
# Модели, которые в меню не показываются, но работу помнят: подпись для них
# берётся отсюда, чтобы в меню не висела модель, которой в нём нет.
_HIDDEN_MODEL_LABELS = {
    "whisper-large-v3-turbo": "Whisper Turbo",
    "t-one": "T-one",
    "zipformer-small": "Zipformer-small",
    "zipformer-small-int8": "Zipformer-small",
    "whisper-small": "Whisper-small",
    "whisper-medium": "Whisper-medium",
}
# Расширенный вид окна и признак «служебное окно»: такое окно Windows не
# показывает на панели задач отдельной кнопкой.
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080


def _make_icon(size: int = 64) -> Image.Image:
    """Значок трея: готовый рисунок микрофона (см. `tray_icon`)."""
    return make_icon(size)


def _as_service_window(hwnd: int) -> int:
    """Пометить окно служебным: на панели задач места ему не будет.

    Окно, которое Windows видит на рабочем столе, получает и место на панели
    задач — с кнопкой питоновского скрипта. Признак «служебное окно»
    (`WS_EX_TOOLWINDOW`) снимает место, не мешая ни значку, ни меню.

    Смена вида окна запускает пересчёт панели задач: без неё уже занятое
    место остаётся висеть до следующего пересчёта.
    """
    if sys.platform != "win32":
        return hwnd
    try:
        user32 = ctypes.windll.user32
        user32.GetWindowLongW.restype = ctypes.c_long
        extended = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        if not extended & _WS_EX_TOOLWINDOW:
            user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, extended | _WS_EX_TOOLWINDOW)
            user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0027)
    except Exception:  # noqa: BLE001
        pass
    return hwnd


class _LeftClickIcon(pystray.Icon):
    """Открывает меню по левому и правому клику."""

    def __init__(
        self,
        *args,
        menu_factory: Callable[[], pystray.Menu] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._menu_factory = menu_factory
        self._menu_dirty = True

    def mark_menu_dirty(self) -> None:
        self._menu_dirty = True

    def _sync_menu_if_needed(self) -> None:
        if not self._menu_dirty or self._menu_factory is None:
            return
        self.menu = self._menu_factory()
        self._menu_dirty = False

    def _show_popup_menu(self) -> None:
        if not self._menu_handle:
            return

        from ctypes import wintypes

        from pystray._util import win32

        win32.SetForegroundWindow(self._hwnd)
        point = wintypes.POINT()
        win32.GetCursorPos(ctypes.byref(point))
        hmenu, descriptors = self._menu_handle
        index = win32.TrackPopupMenuEx(
            hmenu,
            win32.TPM_RIGHTALIGN
            | win32.TPM_BOTTOMALIGN
            | win32.TPM_RETURNCMD,
            point.x,
            point.y,
            self._menu_hwnd,
            None,
        )
        if index > 0:
            descriptors[index - 1](self)

    def _on_notify(self, wparam, lparam):  # type: ignore[no-untyped-def]
        from pystray._util import win32

        if lparam in (win32.WM_LBUTTONUP, win32.WM_RBUTTONUP):
            self._sync_menu_if_needed()
            self._show_popup_menu()
            return
        super()._on_notify(wparam, lparam)

    def _create_window(self, atom):  # type: ignore[no-untyped-def]
        """Служебное окно значка не показывать на панели задач.

        pystray заводит его как обычное окно поверх рабочего стола. Из-за
        такого окна Windows отводит процессу место на панели задач, и
        питоновский скрипт появляется там кнопкой. Признак «служебное окно»
        убирает это место, не мешая значку и меню.
        """
        return _as_service_window(super()._create_window(atom))


class TrayApp:
    def __init__(
        self,
        project_root: Path,
        status_text: str,
        on_exit: Callable[[], None],
        on_restart: Callable[[], None] | None = None,
        on_abort: Callable[[], None] | None = None,
        on_stop_recording: Callable[[], None] | None = None,
        on_toggle_ai: Callable[[bool], None] | None = None,
        on_microphone_change: Callable[[str], None] | None = None,
    ) -> None:
        self._project_root = project_root
        self._idle_tooltip = status_text
        self._activity: ActivityState = "idle"
        self._activity_detail = ""
        self._runtime_info = ""
        self._on_exit = on_exit
        self._on_restart = on_restart
        self._on_abort = on_abort
        self._on_stop_recording = on_stop_recording
        # Имена с «notify»: обработчик, названный как метод класса, затирает
        # этот метод собой, и вызвать его становится нечем.
        self._notify_toggle_ai = on_toggle_ai
        self._on_microphone_change = on_microphone_change
        self._on_hotkey_mode_change: Callable[[str], None] | None = None
        self._icon: pystray.Icon | None = None
        self._ready = threading.Event()
        self._history: deque[str] = deque(maxlen=_HISTORY_SIZE)
        self._history_lock = threading.Lock()
        cfg = config.load_config()
        self._hotkey_mode = cfg.get("hotkey_mode", "hold")
        self._cpu_threads = int(cfg.get("cpu_threads", 6))
        self._ai_enabled = bool(cfg.get("ai_enabled", False))
        self._autostart_enabled = autostart.is_autostart_enabled()
        # Если микрофон сохранён, но сейчас не подключён, пункт в меню всё
        # равно должен показывать выбор человека: он вступит в силу, когда
        # микрофон вставят обратно.
        self._microphone = str(cfg.get("microphone", "") or "").strip()
        self._stream_model = str(cfg.get("recognition", "gigaam") or "gigaam")
        self._panel_style = panel_style.normalize_style(cfg.get("panel_style"))
        self._panel_theme = panel_style.normalize_theme(cfg.get("panel_theme"))
        if self._panel_style not in PAGE_STYLES:
            # Пока на страницу перенесён один вид, остальные на панели были бы
            # заглушкой. Пункт меню остаётся, а по умолчанию берём перенесённый.
            self._panel_style = PAGE_STYLES[0]
        self._status_panel = StatusPanel(
            on_abort=self._handle_abort,
            on_stop_recording=self._handle_stop_recording,
            on_toggle_ai=self._handle_toggle_ai,
            # Окно промпта открывается из подменю «Обработка через ИИ»
            # (и по Esc, пока панель на экране). С панели вход пропал вместе с
            # ползунком «Обработка ИИ», а на первом уровне пункт просили не
            # показывать.
            on_edit_prompt=self.open_prompt_editor,
            ai_enabled=self._ai_enabled,
            ai_ready=bool(str(cfg.get("ai_api_key", "")).strip()),
            style=self._panel_style,
            theme=self._panel_theme,
        )
        self._prompt_editor: PromptEditor | None = None

    def reset_session(self) -> None:
        self._status_panel.reset_session()

    def should_skip_auto_enter(self) -> bool:
        return self._status_panel.skip_auto_enter()

    def ai_enabled(self) -> bool:
        return self._status_panel.ai_enabled()

    def ai_ready(self) -> bool:
        return self._status_panel.ai_ready()

    def refresh_ai_settings(self) -> None:
        """Перечитать настройки обработки и показать их на кнопке панели.

        Ключ правят руками в `config.local.json`, а приложение работает без
        окна: без этого перечитывания кнопка продолжала бы говорить «нет
        ключа» до перезапуска.
        """
        cfg = config.load_config()
        self._status_panel.set_ai_ready(bool(str(cfg.get("ai_api_key", "")).strip()))

    def report_ai_error(self, reason: str) -> None:
        """Обработка не прошла: сказать в уведомлении и пометить кнопку."""
        self._status_panel.set_ai_error(reason)
        self.notify_ai_error(reason)

    def clear_ai_error(self) -> None:
        self._status_panel.set_ai_error(None)

    def mark_transcribed(self) -> None:
        """Распознавание позади: на панели зажигается вторая ступень."""
        self._status_panel.mark_transcribed()

    def finish_ai_stage(self, recovered: bool = True) -> None:
        """Итог обработки ИИ: вторая ступень заполнилась или перечёркнута."""
        self._status_panel.set_ai_finished(recovered)

    def ai_hint(self) -> str:
        return self._status_panel.ai_hint()

    def _handle_abort(self) -> None:
        if self._on_abort is not None:
            self._on_abort()

    def _handle_stop_recording(self) -> None:
        if self._on_stop_recording is not None:
            self._on_stop_recording()

    def _save_ai_enabled(self, enabled: bool) -> None:
        """Записать решение об обработке в настройки.

        Пишут оба входа — пункт меню и кнопка панели. Иначе кнопка жила до
        перезапуска, а после него обработка возвращалась к старому значению.
        """
        self._ai_enabled = enabled
        cfg = config.load_config()
        cfg["ai_enabled"] = enabled
        config.save_config(cfg)
        self._refresh_menu()
        if self._notify_toggle_ai is not None:
            self._notify_toggle_ai(enabled)
        # Включили, а обрабатывать нечем — говорим сейчас, иначе человек
        # узнает об этом только по вставленной необработанной диктовке.
        if enabled and not self._status_panel.ai_ready():
            self.notify_ai_not_ready()

    def _handle_toggle_ai(self, enabled: bool) -> None:
        self._save_ai_enabled(enabled)

    def open_prompt_editor(self) -> None:
        if self._prompt_editor is None:
            self._prompt_editor = PromptEditor(
                load=lambda: load_prompt(self._project_root),
                save=lambda text: save_prompt(self._project_root, text),
            )
        self._prompt_editor.open()

    def set_hotkey_mode_handler(self, handler: Callable[[str], None]) -> None:
        self._on_hotkey_mode_change = handler

    def set_hotkey_mode(self, mode: str) -> None:
        if mode in ("hold", "toggle"):
            self._hotkey_mode = mode
            self._refresh_menu()

    def set_runtime_info(self, info: str) -> None:
        self._runtime_info = info.strip()
        self._refresh_menu()

    def set_stream_label(self, label: str) -> None:
        """Как назвать модель распознавания в меню выбора.

        Принимается и подпись, и значение из `config.json`: убранные из меню
        модели тоже сюда приходят, и записанное значение не должно теряться.
        """
        if label in _STREAM_LABELS:
            self._stream_model = _STREAM_LABELS[label]
            self._refresh_menu()
            return
        known = tuple(_STREAM_LABELS.values()) + tuple(_HIDDEN_MODEL_LABELS)
        if label in known:
            self._stream_model = label
            self._refresh_menu()

    def set_tooltip(self, text: str) -> None:
        self._idle_tooltip = text
        if self._activity == "idle" and self._icon is not None:
            self._icon.title = text

    def set_microphone_level(self, level: float) -> None:
        """Громкость микрофона на панель: панель показывает, что слышно."""
        self._status_panel.set_level(level)

    def set_live_text(self, text: str, active: bool = True) -> None:
        """Текст по ходу речи на панель (потоковое распознавание)."""
        panel = getattr(self._status_panel, "set_live_text", None)
        if panel is not None:
            panel(text, active)

    def flush(self) -> None:
        """Вывести панель на экран сразу, не оставляя очередь на потом."""
        flush = getattr(self._status_panel, "flush", None)
        if flush is not None:
            flush()

    def set_activity(
        self,
        state: ActivityState,
        detail: str = "",
        progress: float | None = None,
    ) -> None:
        state_changed = state != self._activity
        self._activity = state
        self._activity_detail = detail
        self._status_panel.update(state, detail, progress)
        if self._icon is None:
            return

        if state == "recording":
            self._icon.title = "● Запись — говорите"
        elif state == "transcribing":
            title = "Распознаю…"
            if detail:
                title = f"Распознаю… {detail}"
            self._icon.title = title
        else:
            self._icon.title = self._idle_tooltip

        if state_changed:
            self._refresh_menu()

    @staticmethod
    def _preview(text: str) -> str:
        one_line = " ".join(text.split())
        if len(one_line) <= _PREVIEW_LEN:
            return one_line
        return one_line[: _PREVIEW_LEN - 1] + "…"

    def notify_ai_error(self, reason: str) -> None:
        """Сказать, что обработка через ИИ не удалась.

        Молчать об этом нельзя: человек увидит в поле ввода необработанный
        текст и решит, что промпт плохой или модель не работает, — а причина
        в ключе, связи или балансе.

        Всплывающего уведомления нет намеренно: причина остаётся на кнопке
        панели до следующей удачной обработки.
        """
        return

    def notify_ai_not_ready(self) -> None:
        """Обработку включили, а ключа нет. Сказать об этом сразу, а не после диктовки.

        Всплывающего уведомления нет: «ИИ не настроен» уже написано на кнопке
        панели, а где взять ключ — в меню и в README.
        """
        return

    def notify_hotkey_failed(self) -> None:
        """Сказать, что горячая клавиша не работает.

        Молчать нельзя: человек нажимает клавишу, ничего не происходит, и
        выглядит это как поломка приложения, а не как перехват ввода чужим
        процессом. Подсказка значка несёт эту причину вместо всплывающего
        уведомления.
        """
        self.set_tooltip("Диктовка: горячая клавиша НЕ работает")

    def add_transcription(self, text: str) -> None:
        if not text.strip():
            return
        with self._history_lock:
            self._history.appendleft(text.strip())
        self._refresh_menu()

    def _copy_history_item(self, text: str) -> Callable[[pystray.Icon, pystray.MenuItem], None]:
        """Скопировать строку из «Последних».

        Всплывающего «Скопировано» нет: копирование не нуждается в
        подтверждении, а уведомление Windows показывает поверх всего экрана.
        """

        def _handler(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
            try:
                pyperclip.copy(text)
            except Exception:
                return

        return _handler

    def _build_history_menu(self) -> pystray.Menu:
        with self._history_lock:
            items = list(self._history)
        if not items:
            return pystray.Menu(pystray.MenuItem("Пока пусто", None, enabled=False))
        return pystray.Menu(
            *[
                pystray.MenuItem(self._preview(item), self._copy_history_item(item))
                for item in items
            ]
        )

    def _menu_status_text(self, _item: pystray.MenuItem) -> str:
        if self._activity == "recording":
            return "● Запись"
        if self._activity == "transcribing":
            if self._activity_detail:
                return f"Распознаю… {self._activity_detail}"
            return "Распознаю…"
        if self._runtime_info:
            return f"Готов · {self._runtime_info}"
        return "Готов"

    def _refresh_menu(self) -> None:
        if isinstance(self._icon, _LeftClickIcon):
            self._icon.mark_menu_dirty()

    def _build_menu(self) -> pystray.Menu:
        cpu_items = [
            pystray.MenuItem(
                str(n),
                self._select_cpu_threads(n),
                checked=lambda _item, n=n: self._cpu_threads == n,
                radio=True,
            )
            for n in range(1, 11)
        ]
        return pystray.Menu(
            pystray.MenuItem(self._menu_status_text, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Последние", self._build_history_menu()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Режим клавиши",
                pystray.Menu(
                    pystray.MenuItem(
                        "Удержание (отпустить — стоп)",
                        self._select_hotkey_mode("hold"),
                        checked=lambda _item: self._hotkey_mode == "hold",
                        radio=True,
                    ),
                    pystray.MenuItem(
                        "Нажать — старт, ещё раз — стоп",
                        self._select_hotkey_mode("toggle"),
                        checked=lambda _item: self._hotkey_mode == "toggle",
                        radio=True,
                    ),
                ),
            ),
            pystray.MenuItem(
                "Распознавание",
                pystray.Menu(*self._recognition_menu_items()),
            ),
            pystray.MenuItem(
                "Потоки CPU (перезагрузка)",
                pystray.Menu(*cpu_items),
            ),
            # Включение обработки — подменю с двумя переключателями, как
            # «Режим клавиши»: галочка-вкл/выкл не говорила, что за галочка.
            # Текст промпта — здесь же: с панели вход пропал вместе с
            # ползунком «Обработка ИИ», а на первом уровне пункт просили не
            # показывать. Без этой строки окно промпта осталось бы недоступно.
            pystray.MenuItem(
                "Обработка через ИИ",
                pystray.Menu(
                    pystray.MenuItem(
                        "Включена",
                        self._select_ai(True),
                        checked=lambda _item: self._ai_enabled,
                        radio=True,
                    ),
                    pystray.MenuItem(
                        "Выключена",
                        self._select_ai(False),
                        checked=lambda _item: not self._ai_enabled,
                        radio=True,
                    ),
                    pystray.Menu.SEPARATOR,
                    pystray.MenuItem("Промпт обработки…", self._edit_prompt),
                ),
            ),
            pystray.MenuItem(
                "Микрофон",
                pystray.Menu(*self._microphone_menu_items()),
            ),
            pystray.MenuItem(
                "Запуск с Windows",
                self._toggle_autostart,
                checked=lambda _item: self._autostart_enabled,
            ),
            pystray.MenuItem("Перезагрузить", self._restart),
            pystray.MenuItem("Выход", self._exit),
        )

    def _recognition_menu_items(self) -> list[pystray.MenuItem]:
        """Пункты подменю «Распознавание».

        Модель, записанная раньше и убранная из меню (например `t-one`),
        пунктом всё равно видна: иначе в меню не было бы отмечено ничего, и
        непонятно, чем телефон работает. Пункт убранной модели выключен:
        вернуть её можно только правкой `config.json`.
        """
        items = [
            pystray.MenuItem(
                label,
                self._select_recognition(value),
                checked=lambda _item, value=value: self._stream_model == value,
                radio=True,
            )
            for label, value in _STREAM_LABELS.items()
        ]
        if self._stream_model in _HIDDEN_MODEL_LABELS:
            label = _HIDDEN_MODEL_LABELS[self._stream_model]
            items.append(
                pystray.MenuItem(
                    f"{label} (убрана из меню)",
                    None,
                    checked=lambda _item: True,
                    radio=True,
                    enabled=False,
                )
            )
        return items

    def microphone(self) -> str:
        return self._microphone

    def _microphone_menu_items(self) -> list[pystray.MenuItem]:
        """Пункты подменю «Микрофон» на момент открытия меню.

        Меню трея пересобирается на каждое нажатие правой кнопкой, поэтому
        список микрофонов берётся здесь: вынутый из USB микрофон из списка
        пропадает, вставленный появляется. Отдельный подпункт-функция
        не годится: pystray такое подменю молча не показывает.
        """
        items = [
            pystray.MenuItem(
                "Как в Windows (по умолчанию)",
                self._select_microphone(""),
                checked=self._microphone_is(""),
                radio=True,
            ),
            pystray.Menu.SEPARATOR,
        ]
        found = input_devices()
        current_seen = False
        for device in found:
            name = str(device["name"])
            if name == self._microphone:
                current_seen = True
            items.append(
                pystray.MenuItem(
                    str(device["label"]),
                    self._select_microphone(name),
                    checked=self._microphone_is(name),
                    radio=True,
                )
            )
        if self._microphone and not current_seen:
            # Выбранный микрофон сейчас не подключён: пункт остаётся, чтобы
            # выбор не пропал и было видно, чего не хватает.
            items.append(
                pystray.MenuItem(
                    f"{self._microphone} (не подключён)",
                    self._select_microphone(self._microphone),
                    checked=self._microphone_is(self._microphone),
                    radio=True,
                )
            )
        return items

    def _microphone_is(self, name: str) -> Callable[[pystray.MenuItem], bool]:
        return lambda _item: self._microphone == name

    def _select_microphone(
        self, name: str
    ) -> Callable[[pystray.Icon, pystray.MenuItem], None]:
        """Выбрать микрофон: с этого момента диктовка слушает его и запоминает."""

        def _handler(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
            if self._microphone == name:
                return
            self._microphone = name
            cfg = config.load_config()
            cfg["microphone"] = name
            config.save_config(cfg)
            if self._on_microphone_change is not None:
                self._on_microphone_change(name)
            self._refresh_menu()

        return _handler

    def _select_hotkey_mode(self, mode: str) -> Callable[[pystray.Icon, pystray.MenuItem], None]:
        def _handler(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
            if self._hotkey_mode == mode:
                return
            self._hotkey_mode = mode
            cfg = config.load_config()
            cfg["hotkey_mode"] = mode
            config.save_config(cfg)
            if self._on_hotkey_mode_change is not None:
                self._on_hotkey_mode_change(mode)
            self._refresh_menu()

        return _handler

    def _select_recognition(self, value: str) -> Callable[[pystray.Icon, pystray.MenuItem], None]:
        """Выбрать модель распознавания. В меню сейчас одна — GigaAM."""

        def _handler(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
            if self._stream_model == value:
                return
            self._stream_model = value
            cfg = config.load_config()
            cfg["recognition"] = value
            config.save_config(cfg)
            self._refresh_menu()

        return _handler

    def _select_cpu_threads(self, threads: int) -> Callable[[pystray.Icon, pystray.MenuItem], None]:
        def _handler(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
            if self._cpu_threads == threads:
                return
            self._cpu_threads = threads
            cfg = config.load_config()
            cfg["cpu_threads"] = threads
            config.save_config(cfg)
            # Что число применится после перезапуска, сказано в самом пункте меню.
            self._refresh_menu()

        return _handler

    def _select_ai(self, enabled: bool) -> Callable[[pystray.Icon, pystray.MenuItem], None]:
        """Пункт подменю «Обработка через ИИ»: включена или выключена.

        Делает то же, что и прежняя галочка-переключатель: переключает,
        запоминает в настройках и говорит панели, чтобы её ползунок не
        врал.
        """

        def _handler(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
            if self._ai_enabled == enabled:
                return
            self._status_panel.set_ai_default(enabled)
            self._save_ai_enabled(enabled)

        return _handler

    def _toggle_ai(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        """Меню трея и кнопка панели делают одно и то же: переключают и запоминают."""
        enabled = not self._ai_enabled
        # Панель тоже надо сказать про новое значение: без этого кнопка держала
        # бы прежнее состояние и при первом нажатии вела себя вслепую.
        self._status_panel.set_ai_default(enabled)
        self._save_ai_enabled(enabled)

    def _edit_prompt(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        """Открыть окно промпта. В меню пункта больше нет: вход — с панели."""
        self.open_prompt_editor()

    def _toggle_autostart(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        if self._autostart_enabled:
            autostart.disable_autostart()
            self._autostart_enabled = False
        else:
            autostart.enable_autostart(self._project_root)
            self._autostart_enabled = True
        self._refresh_menu()

    def _restart(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        if self._on_restart is not None:
            self._on_restart()
        if self._icon is not None:
            self._icon.stop()

    def _exit(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        self._on_exit()
        if self._icon is not None:
            self._icon.stop()

    def run(self) -> None:
        self._icon = _LeftClickIcon(
            "dictation",
            _make_icon(),
            self._idle_tooltip,
            menu=self._build_menu(),
            menu_factory=self._build_menu,
        )
        self._ready.set()
        self._icon.run()

    def start(self) -> None:
        threading.Thread(target=self.run, daemon=True, name="tray-icon").start()
        self._ready.wait()

    def stop(self) -> None:
        if self._prompt_editor is not None:
            self._prompt_editor.stop()
        self._status_panel.stop()
        if self._icon is not None:
            self._icon.stop()
