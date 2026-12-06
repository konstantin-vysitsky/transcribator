"""Панель диктовки: рисуется в большом размере и уменьшается при показе.

Tk рисует только без сглаживания, и на экранах с масштабом 125–150%
скругления и углы букв выглядели ступеньками, как в низком разрешении.
Поэтому здесь вся панель рисуется картинкой через Pillow: рисунок делается
в два раза крупнее нужного и уменьшается с хорошим сглаживанием. На экране
появляется уже готовое изображение.

Живут так не только корпус и кнопки, но и текст: он нарисован той же
картинкой, а значит идёт с тем же сглаживанием, что и формы.

Вид у панели переключается в одном месте — здесь. Сейчас работает первая
ветка: встроенная графика Tk. Панель и окно промпта пытались перенести на
страницу в браузерном движке, перенос сломался: панель появлялась сама,
кнопки не доходили до Python, окно выходило не по макету. Поэтому от переноса
осталась только вторая ветка `_PageStatusPanel` — задел на будущее. Она не
запускается сама: страницу и её состояние зовёт только тот, кто выберет
страницу явно. Сделанное не выброшено: сама страница лежит в `ui/panel.html`,
`ui/panel.css`, `ui/panel.js`, палитра переводится в переменные CSS, виды
перечислены в `PAGE_STYLES`.
"""
from __future__ import annotations

import ctypes
import json
import math
import os
import sys
import threading
import time
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from PIL import Image, ImageDraw, ImageFont, ImageTk

from dictation import panel_style

ActivityState = Literal["idle", "recording", "transcribing", "processing"]

# --- чем рисуем панель --------------------------------------------------------
#
# `tk` — встроенная графика, рабочая панель, она и стоит по умолчанию.
# `page` — страница в браузерном движке, задел на будущее, не работает.
_SURFACES = ("tk", "page")
_DEFAULT_SURFACE = "tk"

# Виды, перенесённые на страницу. Относятся только к заделу: встроенная
# графика рисует все четыре вида, какие есть в палитре.
PAGE_STYLES = ("black",)

_log: Callable[[str], None] | None = None


def set_logger(logger: Callable[[str], None] | None) -> None:
    """Куда писать причину, если панель почему-то не поднялась.

    `main.py` передаёт сюда запись в `dictation.log` с приставкой
    «интерфейс:». Принимается и до, и после рождения панели.
    """
    global _log
    _log = logger


def _log_line(message: str) -> None:
    if _log is not None:
        try:
            _log(message)
        except Exception:  # noqa: BLE001
            pass


def _env_surface() -> str:
    value = str(os.environ.get("DICTATION_SURFACE", "")).strip().lower()
    return value if value in _SURFACES else ""


def panel_surface() -> str:
    """Каким движком рисуется новая панель.

    По умолчанию — встроенная графика Tk. Страница включается только явно:
    переменной окружения `DICTATION_SURFACE=page`, а не настройкой, чтобы
    сломанный перенос не вернулся сам ни у кого после правки `config.json`.
    """
    surface = _env_surface() or _DEFAULT_SURFACE
    if surface == "page":
        _log_line(
            "выбрана панель-страница, а перенос сломан: панель на встроенной графике"
        )
        return _DEFAULT_SURFACE
    return surface


# --- палитра в переменные CSS: задел для страницы панели ----------------------


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    value = str(color).lstrip("#")[:6]
    return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))


def _rgba(color: str, alpha: float) -> str:
    red, green, blue = _hex_to_rgb(color)
    return f"rgba({red}, {green}, {blue}, {max(0.0, min(1.0, alpha)):.2f})"


# Насколько корпус плотный: сквозь него должно читаться, что за окном, но
# текст остаётся текстом. Значения подобраны на живой панели.
_GLASS: dict[str, tuple[float, float, float]] = {
    "glow": (0.26, 0.42, 0.62),
    "black": (0.30, 0.46, 0.52),
    "smoke": (0.26, 0.42, 0.58),
    "frost": (0.34, 0.40, 0.62),
}


def palette_variables(style: str, theme: str) -> dict[str, str]:
    """Цвета вида и темы как переменные CSS для страницы панели."""
    colors = panel_style.palette(style, theme)  # type: ignore[arg-type]
    pal: dict[str, str] = {str(k): str(v) for k, v in colors.items() if isinstance(v, str)}
    bg = pal.get("bg", "#0b0e13")
    border = pal.get("border", "#26303c")
    top_glow = pal.get("top_glow", bg)
    title = pal.get("title", "#f7f9fc")
    light = sum(_hex_to_rgb(bg)) / 3 > 128
    start, end, tint = _GLASS.get(style, _GLASS["black"])
    smoke = 1.0 if style == "smoke" else 0.0
    done_bg = pal.get("done_bg", "#2f6fd6")
    variables: dict[str, str] = {
        "--radius": "22px" if style == "black" else "16px",
        "--corner": "22px" if style == "black" else "16px",
        "--corner-b": "44px" if style == "black" else "32px",
        "--corner-fill": "#15161a",
        "--pad-x": "16px",
        "--pad-y": "14px",
        "--gap-y": "6px",
        "--done-h": "32px",
        "--btn-radius": "10px" if style in ("black", "glow", "smoke") else "99px",
        "--bg-a": _rgba(mix(bg, "#000000" if not light else "#ffffff", 0.08), start),
        "--bg-b": _rgba(mix(bg, "#ffffff" if not light else "#000000", 0.06), end),
        "--bg-tint-a": _rgba(top_glow, tint),
        "--bg-tint-b": _rgba(bg, tint * 0.6),
        "--border": _rgba(border, 0.9),
        "--gloss": _rgba("#ffffff", 0.34 if light else 0.18),
        "--glow": _rgba(pal.get("bar_halo", "#6aa8ee"), 0.25),
        "--title": title,
        "--muted": mix(title, bg, 0.42),
        "--divider": _rgba(border, 0.9),
        "--accent-left": _rgba(pal.get("accent_left", "#ff8a66"), smoke),
        "--accent-right": _rgba(pal.get("accent_right", "#9d7bff"), smoke),
        "--dot": pal.get("dot", "#ff6f61"),
        "--dot-glow": pal.get("dot_glow", "#ff6f61"),
        "--dot-wave": _rgba(
            pal.get("dot_wave", "#ff6f61"), float(colors.get("dot_glow_alpha", 0.5) or 0.5)
        ),
        "--track": pal.get("track", "#1a2029"),
        "--stage-mark": pal.get("stage_mark", "#1f3550"),
        "--bar-fill": pal.get("bar_fill", "#4f93e8"),
        "--bar-fill-end": pal.get("bar_fill_end", "#6aa8ee"),
        "--bar-halo": _rgba(pal.get("bar_halo", "#7ab6f5"), 0.55),
        "--done-bg": done_bg,
        "--done-top": mix(done_bg, "#ffffff", 0.18),
        "--done-hover": mix(done_bg, "#ffffff", 0.08),
        "--done-border": pal.get("done_border", "#5a9df0"),
        "--done-fg": pal.get("done_fg", "#ffffff"),
        "--done-shadow": _rgba(pal.get("done_shadow", "#3f7ed0"), 0.9),
        "--icon-bg": _rgba(pal.get("icon_bg", "#151a21"), 0.85),
        "--icon-border": pal.get("icon_border", "#232b35"),
        "--icon-fg": pal.get("icon_fg", "#9aa3af"),
        "--icon-hover-bg": _rgba(pal.get("icon_hover_bg", "#3a2023"), 0.9),
        "--icon-hover-fg": pal.get("icon_hover_fg", "#ffb3ab"),
        "--sw-off-bg": _rgba(pal.get("sw_off_bg", "#151a21"), 0.75),
        "--sw-off-border": pal.get("sw_off_border", "#242c36"),
        "--sw-off-fg": pal.get("sw_off_fg", "#9aa5b3"),
        "--sw-off-track": pal.get("sw_off_track", "#2d3641"),
        "--sw-off-knob": pal.get("sw_off_knob", "#7e8896"),
        "--sw-on-bg": _rgba(pal.get("sw_on_bg", "#16334f"), 0.9),
        "--sw-on-border": pal.get("sw_on_border", "#3f7ed0"),
        "--sw-on-fg": pal.get("sw_on_fg", "#eaf3ff"),
        "--sw-on-track": pal.get("sw_on_track", "#3f7ed0"),
        "--sw-on-track-end": pal.get("sw_on_track_end", "#6aa8ee"),
        "--sw-on-knob": pal.get("sw_on_knob", "#ffffff"),
    }
    if smoke:
        # У второго ползунка свой цвет, заметный в виде «Дымчатое».
        variables["--sw2-on-bg"] = _rgba(str(pal.get("sw2_on_bg", "#3d2419")), 0.9)
        variables["--sw2-on-border"] = pal.get("sw2_on_border", variables["--sw-on-border"])
        variables["--sw2-on-fg"] = pal.get("sw2_on_fg", variables["--sw-on-fg"])
        variables["--sw2-on-track"] = pal.get("sw2_on_track", variables["--sw-on-track"])
        variables["--sw2-on-track-end"] = pal.get("sw2_on_track_end", variables["--sw-on-track-end"])
    return variables


def apply_variables(variables: dict[str, str]) -> str:
    """Один вызов страницы, который меняет всю палитру."""
    payload = json.dumps(variables, ensure_ascii=False)
    return (
        "(() => { const v = " + payload + "; "
        "for (const k in v) { document.documentElement.style.setProperty(k, v[k]); } "
        "return true; })()"
    )


def size_variables(width: float, height: float) -> dict[str, str]:
    """Размер окна для страницы, в точках макета.

    В окне без рамки страница узнаёт свои размеры с задержкой, а до этого
    считает себя маленькой: плашка выходит не такой, как в макете. Прямые
    числа снимают эту задержку совсем. Ключи без двух чёрточек: их ставит
    `apply_variables`, а страница читает как `--panel-w` и `--panel-h`.
    """
    return {"panel-w": f"{round(width)}px", "panel-h": f"{round(height)}px"}


def _ui_line(message: str) -> None:
    """Сказать про сбой окна так, чтобы это увидели в журнале."""
    _log_line(message)


# Все размеры ниже — в точках экрана, как в макете HTML. На экране с
# масштабом 125% панель вырастает вместе с системой.
_PANEL_W = 396
_PANEL_PAD_X = 16
_PANEL_PAD_Y = 14
_CONTENT_W = 364
_RADIUS = 0           # края прямые: скругления у панели нет
# Строка состояния при записи: кружок, «Запись — говорите», «Готово» и
# крестик. На распознавании в этой же строке живёт полоса хода, а подпись хода
# стоит в строке под ней (см. `_LAYOUT_REC` и `_LAYOUT_WORK`).
_STATUS_ROW_H = 46
# В промпте «Запись 12 сек» меряется два раза в секунду: по смене строки
# видно, что панель надо перерисовать.
_REC_TICK_MS = 500
_DONE_W = 64
_DONE_H = 32
_ABORT = 32
_DOT_SLOT = 20
_DOT = 10
# Ползунок «Обработка ИИ» — ровно как было до правки (`06b4264`): высота 34,
# черта над ним и 12 точек ниже черты.
_SWITCH_H = 34
_SWITCH_PAD_R = 12
_TRACK_W = 44
_TRACK_H = 24
_KNOB = 18
_TRACK_PAD = 3
_GAP = 8
_SWITCH_ROW_TOP = 12
_DIVIDER_GAP_TOP = 10
_DIVIDER_GAP_BOTTOM = 12
# Раскладка по высоте: при записи строки занимают столько места, сколько в них
# есть, а на работе под ними вырастает строка подписи хода. Прибавляется она
# сверху, к верхнему краю окна; нижний край остаётся на месте, поэтому панель
# растёт вверх, а не ползёт под панель задач. Высота подписи — по буквам мелкой
# подписи с запасом.
_WORK_CAPTION_H = 11 + 1
# Зазор от низа полосы хода до подписи под ней. Раньше было 1 точка: подпись
# сидела вплотную к полосе и читалась как её продолжение.
_CAPTION_GAP = 4
_MARGIN_X = 16
_MARGIN_Y = 48
_DRAG_BORDER = 3
_DRAG_THRESHOLD = 3

_SUPERSAMPLE = 2      # во сколько раз крупнее рисунок в движении: сглаживание в четверть пикселя
_SUPERSAMPLE_MAX = 3  # больше не растем: память растёт квадратом
_RENDER_DELAY_MS = 8  # наведение и нажатие: рисунок собирается не на каждый пиксель мыши
_PULSE_MS = 33
_PULSE_PEAK_MS = 120
_PULSE_BEAT_S = 1.1
# Частое мерцание кружка записи: раз в столько-то секунд по таймеру, плавно
# от полной яркости к тише и обратно. От прихода данных оно не зависит.
_BLINK_HZ = 2.0
# Насколько мерцание гасит кружок: тише всего — на четверть от яркости.
# Не в ноль: кружок видно всегда, но видно и то, что он живёт.
_BLINK_FADE = 0.72
# Полоса хода работы: заливка подходит к новой доле за _EASE_MS, а пока
# идёт обработка, по ней бежит светлая волна — движение видно даже когда
# доля не меняется (модель думает, а время не идёт).
_BAR_H = 10
_BAR_MS = 40
_EASE_MS = 160
_EASE_STEPS = 6
_SHEEN_STRIP = 72
_STAGE_CLEAR = 9    # место вокруг полосы: мягкое пятно у её конца не должно срезаться
_COLOR_STEPS = 8
_COLOR_MS = 20
_ICON_ABORT = "\ue711"
_ICON_FALLBACK = "\u2715"

_FONT_BODY = ("C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/segoeui.ttf")
_FONT_SMALL = ("C:/Windows/Fonts/segoeuisb.ttf", "C:/Windows/Fonts/segoeui.ttf")
_FONT_ICONS = ("C:/Windows/Fonts/SegoeIcons.ttf", "C:/Windows/Fonts/seguisym.ttf")

_SHEEN_MS = 1600  # сколько свет идёт от начала полосы до конца
# Долгое нажатие на ползунок «Обработка ИИ» открывает окно промпта. Время
# взято с запасом: обычное нажатие длится меньше десятых долей секунды.
_LONG_PRESS_S = 0.9
# Признак зажатой левой кнопки мыши в поле `state` события Tk.
_B1_MASK = 0x0100


def _seconds_note(seconds: float) -> str:
    """Сколько длилась обработка: «ИИ · 3,2 с»."""
    return f"· {seconds:.1f} с".replace(".", ",")


def _record_note(seconds: float) -> str:
    """Сколько уже длится запись: «Запись 12 сек».

    Меньше минуты — секундами, дальше — минуты и секунды. Числа копятся, а
    строка меняется целиком: по ней панель понимает, что пора перерисоваться.
    """
    whole = max(0, int(seconds))
    if whole < 60:
        return f"Запись {whole} сек"
    return f"Запись {whole // 60}:{whole % 60:02d}"



# --- цвета -------------------------------------------------------------------


def _rgb_to_hex(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{max(0, min(255, round(c))):02x}" for c in rgb)


def mix(color_a: str, color_b: str, t: float) -> str:
    """Смешать два цвета: t=0 — первый, t=1 — второй."""
    t = max(0.0, min(1.0, t))
    a = _hex_to_rgb(color_a)
    b = _hex_to_rgb(color_b)
    return _rgb_to_hex(
        (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)
    )


def _hex_rgba(color: str) -> tuple[int, int, int, int]:
    """Цвет с прозрачностью: восемь знаков — своя, шесть — сплошной."""
    value = str(color).lstrip("#")
    r, g, b = _hex_to_rgb(value[:6])
    a = int(value[6:8], 16) if len(value) >= 8 else 255
    return (r, g, b, a)


def _solid(color: str) -> str:
    """Цвет без прозрачности: Tk восьмизначный не понимает."""
    return "#" + str(color).lstrip("#")[:6]


def _rgba(color: str, alpha: float) -> tuple[int, int, int, int]:
    r, g, b = _hex_to_rgb(color)
    return (r, g, b, max(0, min(255, round(alpha * 255))))


# --- шрифты ------------------------------------------------------------------


@dataclass(frozen=True)
class _Fonts:
    body: tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, int]
    small: tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, int]
    title: tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, int]
    icon: tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, int]
    tiny: tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, int]


# Шрифты по имени файла и размеру: каждый читается с диска и тонко
# настраивается заново, а это заметная доля работы над каждым кадром. Запас
# один на весь процесс — шрифт в нём не меняется, его только используют.
_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


def _load_font(paths: tuple[str, ...], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    key = (paths[0], int(size))
    stored = _FONT_CACHE.get(key)
    if stored is not None:
        return stored
    for path in paths:
        try:
            font = ImageFont.truetype(path, size)
            _FONT_CACHE[key] = font
            return font
        except OSError:
            continue
    font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


# Весь текст панели крупнее макета на пятую часть: мелкие подписи на
# пёстром фоне читались плохо. Растёт и значок крестика — иначе он терялся
# бы рядом с крупной подписью.
_TEXT_GAIN = 1.2


def _fonts(scale: float, supersample: int = _SUPERSAMPLE_MAX) -> _Fonts:
    def size(points: float) -> int:
        return max(8, round(points * _TEXT_GAIN * scale * supersample))

    return _Fonts(
        body=(_load_font(_FONT_BODY, size(9.5)), size(9.5)),
        small=(_load_font(_FONT_SMALL, size(9)), size(9)),
        title=(_load_font(_FONT_BODY, size(10.5)), size(10.5)),
        icon=(_load_font(_FONT_ICONS, size(10)), size(10)),
        tiny=(_load_font(_FONT_SMALL, size(8.5)), size(8.5)),
    )


def _icon_char() -> str:
    try:
        font = ImageFont.truetype(_FONT_ICONS[0], 16)
        mask = font.getmask(_ICON_ABORT)
        bbox = mask.getbbox() if hasattr(mask, "getbbox") else None
        if bbox:
            return _ICON_ABORT
    except OSError:
        pass
    return _ICON_FALLBACK


def _text_size(
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont, text: str
) -> tuple[int, int]:
    if isinstance(font, ImageFont.FreeTypeFont):
        left, top, right, bottom = font.getbbox(text)
        return right - left, bottom - top
    return font.getsize(text)


# --- кнопки и ползунки: их состояния ----------------------------------------


@dataclass
class _ButtonState:
    text: str
    fill: str
    fg: str
    border: str
    shadow: str = ""
    radius: int = 8
    w: int = 0
    h: int = 0
    icon: bool = False


class _SwitchState:
    def __init__(self, text: str, secondary: bool) -> None:
        self.text = text
        self.secondary = secondary
        self.progress = 1.0   # от выключенного к включённому: 0..1
        self.hover = False


def _button_released(event: tk.Event) -> bool:
    """Отпущена ли кнопка мыши в этом событии.

    У `<B1-Motion>` тоже бывает поле `state` с зажатой кнопкой; отпуск
    узнаётся по её отсутствию, а если состояния в событии нет (его шлют
    проверки) — считаем, что кнопку отпустили.
    """
    state = getattr(event, "state", 0)
    try:
        return not (int(state) & _B1_MASK)
    except (TypeError, ValueError):
        return True


def _is_panel_background(widget: tk.Misc, panel: "StatusPanel") -> bool:
    """Можно ли тащить панель, схватившись за этот виджет.

    Панель таскается за любое место, кроме кнопок. Перечислять классы
    виджетов нельзя: в живом приложении клик приходит то в Canvas, то в
    Frame, то в Label — набор зависит от того, что нарисовано под курсором.
    Поэтому проверяем обратное: виджет не принадлежит ни одной кнопке.
    """
    if sys.platform != "win32":
        return False
    # Ползунок «Автоотправка» рисуется прямо на рисунке (см. `_switch`), а не
    # отдельным виджетом, и в этом списке его нет; «Обработка ИИ» осталась в
    # коде, но на панели её не видно.
    for button in (
        getattr(panel, "_stop_btn", None),
        getattr(panel, "_abort_btn", None),
        getattr(panel, "_ai_btn", None),
    ):
        if button is None:
            continue
        try:
            if widget is button or str(widget).startswith(str(button)):
                return False
        except tk.TclError:
            continue
    return True


def _transparency_on() -> bool:
    """Включена ли прозрачность в оформлении Windows.

    Это настройка человека, а не наша: при выключенной Windows не рисует
    размытие и не делает окна полупрозрачными. Спрашиваем при каждой
    проверке — её меняют и ждут, что панель пойдёт следом.
    """
    if sys.platform != "win32":
        return False
    try:
        import winreg  # noqa: PLC0415

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "EnableTransparency")
        return bool(int(value))
    except (OSError, ValueError, ImportError):
        return False


class _GlassWindow:
    """Полупрозрачное окно: панель показывается тоньше, чем нарисована.

    Tk рисует непрозрачный прямоугольник. Windows умеет показать окно в долю
    от плотности, и тогда рисунок панели ложится на экран полупрозрачным:
    сквозь него видно рабочий стол.

    Складутся ли две прозрачности вместе, проверено на этой Windows: если
    прозрачностью пользуется и само окно (слоёное окно системы), рисунок
    пропадает и на месте панели остаётся один сплошной цвет. Поэтому работает
    путь через Tk: рисунок плотный, а окно показывает его в долю.

    Прозрачные клетки рисунка при этом не пропадут сами: окно их закрасит
    своим цветом. Пока этого не обойти — обойти пробовали тремя способами.
    """

    def __init__(self) -> None:
        self.ok = False
        self.mode = ""
        self.reason = ""
        self._user32 = None
        self._wintypes = None
        self._hwnd = 0
        self._installed = False

    def install(self, window: tk.Toplevel) -> bool:
        if sys.platform != "win32":
            self.reason = "не Windows"
            return False
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
        except OSError as error:
            self.reason = f"системные вызовы не нашлись: {error}"
            return False
        from ctypes import wintypes  # noqa: PLC0415

        self._user32 = user32
        self._wintypes = wintypes
        self._window = window
        self._setup_calls()
        try:
            window.update_idletasks()
            # Виджет Tk — не окно верхнего уровня: сперва находим его окно.
            self._hwnd = int(user32.GetAncestor(wintypes.HWND(int(window.winfo_id())), 2))
        except Exception as error:  # noqa: BLE001
            self.reason = f"окно не нашлось: {error}"
            return False
        self._installed = True
        # Прозрачность в оформлении Windows панели не нужна: она плотная.
        # Прежняя проверка здесь оставляла окно обычным, с рамкой Windows, а
        # рамка и приносила справа полосу прокрутки.

        # Панель плотная. Слоёное окно ей не годится: на нём Windows рисует
        # из окна одно место, и на экране остаётся пустой прямоугольник —
        # ни рисунка, ни кнопок. Без него окно плотное и показывает себя
        # целиком. Поэтому окно только без рамки и поверх других.
        self.ok = self._apply()
        if self.ok:
            self.mode = "plain"
            self.mark_service_window()
        if not self.ok:
            self.reason = self.reason or "система отказала"
        return self.ok

    def _refresh_hwnd(self) -> bool:
        """Перечитать системный номер окна: Tk его пересоздаёт.

        Смена «без рамки» в Tk уничтожает прежнее окно и заводит новое с
        новым номером. Прежний номер после этого недействителен: запросы к
        нему молча возвращают пустоту, стиль не ставится, и на панели задач
        появляется кнопка питоновского скрипта. Поэтому номер берётся заново
        перед каждым изменением вида.
        """
        window = self._window
        if window is None:
            return False
        try:
            self._hwnd = int(
                self._user32.GetAncestor(self._wintypes.HWND(int(window.winfo_id())), 2)
            )
        except Exception:  # noqa: BLE001
            return False
        return bool(self._hwnd)

    def mark_service_window(self) -> None:
        """Отметить окно служебным и убрать панель задач с экрана.

        Панель обязана быть служебным окном всё время, пока она видна: иначе
        Windows даёт процессу место на панели задач, и там появляется кнопка
        питоновского скрипта. Признак слетает дважды — когда Tk пересоздаёт
        окно на смену «без рамки» и когда сам Tk трогает вид окна ради
        прозрачности. Поэтому метка ставится заново после каждого показа.
        """
        if not self._installed or self._user32 is None:
            return
        if not self._refresh_hwnd():
            return
        try:
            window = self._wintypes.HWND(self._hwnd)
            style = self._user32.GetWindowLongW(window, -16)
            extended = self._user32.GetWindowLongW(window, -20)
            wanted_style = style & ~0x00200000 & ~0x00100000
            wanted_extended = extended | 0x00000080
            if wanted_style == style and wanted_extended == extended:
                return
            self._user32.SetWindowLongW(window, -16, wanted_style)
            self._user32.SetWindowLongW(window, -20, wanted_extended)
            # Смена вида окна запускает пересчёт панели задач и убирает с
            # окна полосу прокрутки: без пересчёта занятое место остаётся
            # висеть, а белая полоса остаётся на своём месте.
            self._user32.SetWindowPos(window, None, 0, 0, 0, 0, 0x0027)
        except Exception:  # noqa: BLE001
            pass

    def make_opaque(self) -> None:
        """Снять с окна полупрозрачность совсем: панель плотная."""
        if not self._installed or self._user32 is None:
            return
        window = self._wintypes.HWND(self._hwnd)
        try:
            extended = self._user32.GetWindowLongW(window, -20)
            self._user32.SetWindowLongW(window, -20, extended & ~0x00080000)
        except Exception:  # noqa: BLE001
            pass

    def _setup_calls(self) -> None:
        """Размеры и формы вызовов: 32-битные числа и указатели надо объявлять."""
        user32, w = self._user32, self._wintypes
        user32.GetAncestor.restype = w.HWND
        user32.GetAncestor.argtypes = [w.HWND, ctypes.c_uint]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.GetWindowLongW.argtypes = [w.HWND, ctypes.c_int]
        user32.SetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [w.HWND, ctypes.c_int, ctypes.c_long]
        user32.SetWindowPos.restype = ctypes.c_bool
        user32.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, ctypes.c_uint]

    def reapply(self) -> bool:
        """Поставить окну «без рамки и без прозрачности» после показа.

        Показанное окно Tk одевает в рамку Windows и может сделать слоёным.
        Рамка держит справа 17 точек под полосу прокрутки, и на панели
        появляется голая белая полоса: рисунок туда не доходит. Поэтому
        после каждого показа окно снова просят жить без рамки и без
        прозрачности, а размер ставится после этого.
        """
        if not self.ok:
            return False
        return self._apply()

    def _apply(self) -> bool:
        w = self._wintypes
        if not self._refresh_hwnd():
            return False
        window = w.HWND(self._hwnd)
        try:
            style = self._user32.GetWindowLongW(window, -16)
            extended = self._user32.GetWindowLongW(window, -20)
            # Окно без рамки. Прозрачности нет ни в стиле, ни в расширенном
            # стиле, поэтому Tk не заводит ни полос прокрутки, ни слоёного
            # окна — а именно слоёное окно и портило панель.
            #
            # Полосы прокрутки в самом стиле окна быть не должно: с ней окно
            # шириной 396 точек отдаёт рисунку 379, а остальные 17 занимает
            # белая полоса во всю высоту. Признак этот ставится не нами, а
            # возвращается окну само; поэтому он снимается здесь каждый раз.
            style = style & ~0x00200000 & ~0x00100000
            style = style & ~0x00080000 & ~0x00040000
            # Окно без рамки восстанавливается в стиль по умолчанию, и флаг
            # «служебное окно» с него слетает. Без флага панель получает
            # кнопку на панели задач рядом с питоновским процессом. Поэтому
            # флаг ставится здесь же, при каждом показе окна.
            extended = (extended & ~0x00080000) | 0x00000080
            self._user32.SetWindowLongW(window, -16, style)
            self._user32.SetWindowLongW(window, -20, extended)
        except Exception as error:  # noqa: BLE001
            self.reason = f"стиль окна: {error}"
            return False
        return True


def _screen_size() -> tuple[int, int]:
    """Размер экрана в точках окна.

    Tk считает дюйм в 72 точки, а Windows — в 96, поэтому `winfo_screenwidth`
    на масштабе 200% отдаёт вдвое больше настоящего. При настоящем дюйме
    экрана отсюда выходит ровно число точек, в которых Tk держит окно: так
    место панели считается в тех же единицах, что и её размер.
    """
    if sys.platform != "win32":
        return (0, 0)
    try:
        user32 = ctypes.windll.user32
        # Windows смотрит на процесс: окна Tk уже знают о масштабе экрана.
        return (int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1)))
    except Exception:  # noqa: BLE001
        return (0, 0)


def _screen_width(root: tk.Misc) -> int:
    width = _screen_size()[0]
    return width or int(root.winfo_screenwidth())


def _screen_height(root: tk.Misc) -> int:
    height = _screen_size()[1]
    return height or int(root.winfo_screenheight())


def _hide_from_taskbar(window: tk.Misc) -> None:
    """Отметить окно Tk служебным: Windows не покажет его на панели задач.

    У панели есть главное окно Tk, скрытое от глаз. Оно невидимо, но Windows
    всё равно держит для процесса место на панели задач, и его получает
    кнопка питоновского скрипта. Признак «служебное окно» такого места не даёт.
    """
    if sys.platform != "win32":
        return
    try:
        window.update_idletasks()
        user32 = ctypes.windll.user32
        user32.GetWindowLongW.restype = ctypes.c_long
        hwnd = int(user32.GetAncestor(int(window.winfo_id()), 2))
        if not hwnd:
            return
        extended = user32.GetWindowLongW(hwnd, -20)
        user32.SetWindowLongW(hwnd, -20, extended | 0x00000080)
    except Exception:  # noqa: BLE001
        pass


def _rounded(d: ImageDraw.ImageDraw, box: tuple[float, float, float, float],
             radius: float, fill: Any = None, outline: Any = None,
             width: int = 1) -> None:
    """Прямоугольник со скруглением. Координаты — в точках рисунка."""
    d.rounded_rectangle(box, radius=max(0, radius), fill=fill, outline=outline, width=width)


class StatusPanel:
    """Панель диктовки. Снаружи одна и та же, чем бы она ни рисовалась.

    Имя не затирается ветками: `main.py` и `tray.py` зовут `StatusPanel`.
    Какой движок работает, решает `__new__`: по умолчанию встроенная графика
    Tk, страница — только по явному выбору и сейчас не работает вовсе.
    """

    def __new__(cls, *args: Any, **kwargs: Any) -> Any:
        """Выбрать движок и построить окно сразу: умолчание — Tk."""
        target = _PageStatusPanel if panel_surface() == "page" else _TkStatusPanel
        if target is _PageStatusPanel:
            # Перенос сломан: страница не поднимется, панель осталась бы пустой.
            # Причина уже записана в журнал, здесь — рабочая ветка.
            target = _TkStatusPanel
        panel = object.__new__(target)
        # Инициализацию зовём здесь, а не отдаём её питону: объект другого
        # класса питон своей инициализацией не угощает.
        target.__init__(panel, *args, **kwargs)
        return panel


class _TkStatusPanel:
    """Панель на встроенной графике Tk — рабочая.

    Рисуется Pillow картинкой крупнее нужного и уменьшается со сглаживанием:
    Tk сам сглаживать не умеет. Снаружи у неё тот же набор методов, что был
    до переноса на страницу: `update`, `set_level`, `mark_transcribed`,
    `set_ai_finished`, `set_ai_default`, `set_ai_ready`, `set_ai_error`,
    `ai_enabled`, `ai_ready`, `ai_hint`, `skip_auto_enter`, `reset_session`,
    `set_style`, `set_theme`, `stop`, `page_state`.
    """

    def __init__(
        self,
        on_abort: Callable[[], None] | None = None,
        on_stop_recording: Callable[[], None] | None = None,
        on_toggle_ai: Callable[[bool], None] | None = None,
        ai_enabled: bool = False,
        ai_ready: bool = True,
        on_edit_prompt: Callable[[], None] | None = None,
        *,
        style: str | None = None,
        theme: str | None = None,
    ) -> None:
        self._on_abort = on_abort
        self._on_stop_recording = on_stop_recording
        # Имена с «notify» намеренно: обработчики, названные как методы класса
        # (`_on_toggle_ai`), затирают эти методы собой, и кнопка начинает звать
        # не панель, а внешний код — с чужими аргументами.
        self._notify_toggle_ai = on_toggle_ai
        self._root: tk.Tk | None = None
        self._window: tk.Toplevel | None = None
        self._label: tk.Label | None = None
        self._photo: ImageTk.PhotoImage | None = None
        # Тот самый кадр, что стоит в окне: для снимков панели в проверках.
        self._frame_image: Image.Image | None = None
        self._image: Image.Image | None = None
        self._glass = _GlassWindow()

        # Границы нажатий в точках экрана: по ним определяем, куда пришёл клик.
        self._hit_stop: tuple[int, int, int, int] | None = None
        self._hit_abort: tuple[int, int, int, int] | None = None
        # «Автоотправка» — плашка у левого края нижней полосы шириной по
        # содержимому: во всех видимых состояниях, включая распознавание, чтобы
        # её можно было включить или выключить на ходу.
        self._hit_auto: tuple[int, int, int, int] | None = None
        # Ползунка «Обработка ИИ» на панели нет: его просили убрать. Код
        # обработки жив (`_ai_btn`), поэтому здесь только пустое место.
        self._hit_ai: tuple[int, int, int, int] | None = None

        self._stop_btn = _ButtonState("Готово", "", "", "")
        self._abort_btn = _ButtonState("", "", "", "", icon=True)
        self._auto_enter_btn = _SwitchState("Автоотправка", False)
        self._ai_btn = _SwitchState("Обработка ИИ", True)
        # Нижняя полоса панели на время распознавания: снизу остаётся один
        # ползунок «Обработка ИИ», на всю ширину — половина выглядела бы
        # обрезанной.
        self._bottom_ai_only = False
        # Открыть окно промпта. Пункт «Промпт обработки…» убран из меню
        # первого уровня; вход — долгое нажатие на ползунок «Обработка ИИ»
        # (см. `_on_mouse_down`).
        self._on_edit_prompt = on_edit_prompt
        # Нажатие на ползунок ИИ и его долгая обязанность: короткое
        # отпускание переключает обработку, долгое открывает окно промпта.
        self._press: dict[str, object] | None = None
        self._long_ready = False

        # `_ai_ready` — настроена ли обработка. Включённый ползунок при пустом
        # ключе выглядит как рабочий, а текст вставляется необработанным:
        # человек видит это и решает, что сломано приложение. Надпись на
        # ползунке должна говорить, что ещё не готово.
        self._ai_ready = ai_ready
        self._ai_last_error: str | None = None
        self._ai_btn.text = "ИИ не настроен" if not ai_ready else ("ИИ выкл" if not ai_enabled else "Обработка ИИ")

        # Вид и тема. Значения приходят из настроек; здесь только проверка
        # на случай, если настройки позвали напрямую.
        self._theme_choice = panel_style.normalize_theme(theme)
        self._style = panel_style.normalize_style(style)
        self._system_theme = panel_style.system_theme()
        self._alive = True
        self._ss = _SUPERSAMPLE
        self._fonts = _fonts(1.0)
        self._palette: dict[str, Any] = {}
        self._icon = _icon_char()
        self._recompute_palette()

        self._state: ActivityState = "idle"
        self._detail = ""
        # Четыре доли хода. `_progress` — то, что сказал вызывающий код,
        # `_shown` — то, что видно: оно подходит к цели плавно.
        self._progress = 0.0
        self._shown = 0.0
        self._ai_progress = 0.0
        self._ai_shown = 0.0
        self._ai_note = ""
        self._ai_elapsed = 0.0
        self._ai_started = time.monotonic()
        self._transcribe_done = False
        self._ai_result: bool | None = None  # True — вышло, False — нет
        self._bar_started = time.monotonic()
        self._bar_job: str | None = None
        self._hover_auto = False
        self._hover_ai = False
        self._hover_stop = False
        self._hover_abort = False
        self._pressed_stop_until = 0.0
        self._pressed_abort_until = 0.0
        self._pulse_started = 0.0
        self._render_job: str | None = None
        self._pulse_job: str | None = None
        # Часы записи: подпись «Запись 12 сек» и то, что сейчас написано.
        self._record_job: str | None = None
        self._shown_record_caption = ""
        # Сколько кадров мигания прошло. Растёт сам, по таймеру: по нему видно,
        # идёт ли мигание, даже когда на панель не приходит ни одной вести.
        self._pulse_frames = 0
        # Сколько раз кружок записи нарисован: по счётчику видно, что мерцание
        # идёт кадр за кадром, а не держится одним кадром от вести к вести.
        self._draw_count = 0
        # Идёт ли сейчас рисунок панели: второй рисунок поверх первого не
        # начинается (см. `_render`).
        self._rendering = False
        # Куда легли подписи этого кадра и место кружка записи: по ним
        # проверки вёрстки ищут наезды и выходы за окно.
        self._texts: list[tuple[str, tuple[int, int, int, int]]] = []
        self._dot_box: tuple[int, int, int, int] | None = None
        # Подпись хода, какая ляжет на этот рисунок: строка, место и цвет.
        self._caption_text = ""
        self._caption_at = (0, 0)
        self._caption_color = "#ffffff"
        self._caption_room = (0, 0)
        self._tween_job: str | None = None
        self._bitmap_anim_job: str | None = None
        self._bitmap_anim_until = 0.0

        self._drag_active = False
        self._drag_press: tuple[int, int] | None = None
        self._drag_offset = (0, 0)
        self._drag_moved = False
        self._flash_until = 0.0
        # Начало записи: по нему считается время, которое видно в `page_state`.
        self._recording_since: float | None = None
        # Окно панели: стоит ли оно на экране. Чередование ступеней и доли
        # распознавания не должны переставлять окно.
        self._window_shown = False
        # Где окно стоит: (x, y, ширина, высота). По этому месту проверки
        # смотрят, не ушёл ли нижний край под панель задач.
        self._shown_box: tuple[int, int, int, int] | None = None

        self._skip_auto_enter = threading.Event()
        # `_alive` гаснет при остановке: после выхода из цикла окна очередь
        # Tk закрыта, а любой запрос в неё пишет ошибку в журнал.
        self._alive = True
        # Одно состояние на ползунок и на решение в main.py. Отдельного
        # «пропуска на сессию» нет: нажатие по ползунку пишется в настройки
        # и живёт до следующего нажатия, а не до перезапуска.
        self._ai_enabled = ai_enabled
        self._ai_default_enabled = ai_enabled

        self._ready = threading.Event()
        self._size: tuple[int, int] = (_PANEL_W, 0)
        # Поток, в котором заведено окно Tk, и признак «разговор с Tk убран»
        # (см. `stop_safely`).
        self._root_thread: threading.Thread | None = None
        self._tk_cleared = threading.Event()
        threading.Thread(target=self._run_guarded, daemon=True, name="status-panel").start()
        self._ready.wait(timeout=5.0)
        if self._root is None:
            _ui_line("панель не поднялась: окно не построилось")

    # --- масштаб и палитра --------------------------------------------------

    def _spec(self, value: float) -> int:
        return max(1, round(value * self._scale))

    @property
    def _scale(self) -> float:
        """Во сколько раз панель крупнее макета, точка в точку.

        Ноль означает «как в макете»: 396 точек шириной, текст 9,5 пункта.
        Tk при этом дюйм считает равным 72 точкам, а Windows — 96, поэтому за
        основу берётся не `tk_scaling`, а частота точек экрана из
        `winfo_fpixels`: она уже учитывает системное увеличение, и на 125%
        панель выйдет крупнее, на 100% — ровно как в макете.

        Размер не настраивается: панель всегда идёт за системой, как в макете.
        Текст живёт в тех же единицах, что и клетка рисунка, поэтому при любом
        размере он выглядит одинаково чётко — просто крупнее или мельче.
        """
        root = self._root
        if root is None:
            return 1.0
        try:
            ppi = float(root.winfo_fpixels("1i"))
        except (tk.TclError, ValueError):
            return 1.0
        # winfo_fpixels при системном масштабе 125% даёт 120, при 150% — 144.
        return max(1.0, min(3.0, round(ppi / 96.0, 2)))

    @property
    def palette(self) -> dict[str, Any]:
        return self._palette

    @property
    def style(self) -> str:
        return self._style

    @property
    def theme_choice(self) -> str:
        return self._theme_choice

    def _icon_font_available(self) -> bool:
        return self._icon == _ICON_ABORT

    def _recompute_palette(self) -> None:
        resolved = panel_style.resolve_theme(self._theme_choice, self._system_theme)
        colors = panel_style.palette(self._style, resolved)  # type: ignore[arg-type]
        r, g, b = _hex_to_rgb(str(colors["bg"]))
        colors["__luma"] = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
        self._palette = colors
        # Цвет окна под рисунком — тоже палитра вида и темы: при смене вида
        # он должен смениться вместе с рисунком. У стекла окно служит только
        # подложкой под картинку.
        window = getattr(self, "_window", None)
        label = getattr(self, "_label", None)
        color = self._window_color()
        try:
            if window is not None:
                window.configure(bg=color)
            if label is not None:
                label.configure(bg=color)
        except tk.TclError:
            pass

    def _light(self) -> bool:
        return float(self._palette.get("__luma", 0)) > 0.5

    # --- цвета состояний ----------------------------------------------------

    def _stop_colors(self, active: bool) -> tuple[str, str, str, str]:
        pal = self._palette
        return (
            mix(str(pal["done_bg"]), "#ffffff", 0.10) if active else str(pal["done_bg"]),
            str(pal["done_fg"]),
            str(pal["done_border"]),
            str(pal.get("done_shadow", "")) if self._light() else "",
        )

    def _abort_colors(self, active: bool) -> tuple[str, str, str]:
        pal = self._palette
        if active:
            return str(pal["icon_hover_bg"]), str(pal["icon_hover_fg"]), str(pal["icon_hover_bg"])
        return str(pal["icon_bg"]), str(pal["icon_fg"]), str(pal["icon_border"])

    def _switch_colors(self, secondary: bool, t: float, hover: bool) -> dict[str, str]:
        pal = self._palette
        if secondary and "sw2_on_track" in pal:
            bg_off, bg_on = pal["sw_off_bg"], pal["sw2_on_bg"]
            border_off, border_on = pal["sw_off_border"], pal["sw2_on_border"]
            fg_off, fg_on = pal["sw_off_fg"], pal["sw2_on_fg"]
            track_off, track_a = pal["sw_off_track"], pal["sw2_on_track"]
            track_b = pal.get("sw2_on_track_end", track_a)
            knob_off, knob_on = pal["sw_off_knob"], pal["sw2_on_knob"]
        else:
            bg_off, bg_on = pal["sw_off_bg"], pal["sw_on_bg"]
            border_off, border_on = pal["sw_off_border"], pal["sw_on_border"]
            fg_off, fg_on = pal["sw_off_fg"], pal["sw_on_fg"]
            track_off, track_a = pal["sw_off_track"], pal["sw_on_track"]
            track_b = pal.get("sw_on_track_end", track_a)
            knob_off, knob_on = pal["sw_off_knob"], pal["sw_on_knob"]
        if hover:
            border_on = mix(str(border_on), str(fg_on), 0.35)
        return {
            "bg": mix(str(bg_off), str(bg_on), t),
            "border": mix(str(border_off), str(border_on), t),
            "fg": mix(str(fg_off), str(fg_on), t),
            "track": mix(str(track_off), mix(str(track_a), str(track_b), t), t),
            "knob": mix(str(knob_off), str(knob_on), t),
        }

    # --- построение окна ----------------------------------------------------

    def _run(self, *, started_from_main: bool = False) -> None:
        return self._build_window(started_from_main=started_from_main)

    def _build_window(self, *, started_from_main: bool = False,
                      entered_by_owner: bool = False) -> None:
        root = tk.Tk()
        root.withdraw()
        _hide_from_taskbar(root)
        self._root = root
        scale = self._scale
        self._fonts = _fonts(scale)
        self._recompute_palette()

        window = tk.Toplevel(root)
        window.withdraw()
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        window.configure(bg=self._window_color())
        window.bind("<Button-1>", self._on_mouse_down, add="+")
        window.bind("<B1-Motion>", self._on_drag_move, add="+")
        window.bind("<ButtonRelease-1>", self._on_mouse_up, add="+")
        window.bind("<Motion>", self._on_motion, add="+")
        window.bind("<Leave>", lambda _e: self._set_hover(None), add="+")
        # Esc — запасной вход в окно промпта: если отпускание мыши потерялось
        # (окно перетащили, фокус ушёл), промпт всё равно можно открыть.
        window.bind("<Escape>", self._on_escape, add="+")
        self._window = window

        # Стекло: окно показывается в долю своей плотности, и панель выходит
        # тонкой и полупрозрачной. Не вышло — панель остаётся плотной, как
        # раньше: рисунок тогда сплющивается, а окно держит скруглённый край.
        self._glass = _GlassWindow()
        self._glass.install(window)

        # Рисунок кладётся прямо на окно. Холст Tk для этого не годится: окно
        # без рамки бывает на 17 точек уже своей ширины, и на узком холсте Tk
        # заводит справа серую полосу прокрутки, а картину сдвигает вниз.
        # Метка места под картинку не просит: ею окно не пересобирается.
        label = tk.Label(window, bd=0, highlightthickness=0, padx=0, pady=0,
                         anchor="nw", bg=self._window_color())
        label.place(x=0, y=0, width=self._size[0], height=self._size[1])
        self._label = label

        self._size = (self._spec(_PANEL_W), self._spec(170))

        self._render()
        self._ready.set()
        root.after(1500, self._watch_system_theme)
        root.mainloop()

    def _run_guarded(self) -> None:
        """Построить окно в своём потоке и не уронить приложение при сбое.

        Панель живёт в отдельном потоке: исключение из него пишется в журнал
        как поломка всего приложения, хотя диктовка без панели работает.
        Поэтому причина уходит одной строкой в журнал, а панель, которая не
        поднялась, отвечает на все запросы как пустая.

        Но только если этот поток — главный. Окно Tk, заведённое рабочим
        потоком, на части машин не живёт вовсе: Tk отвечает
        «Calling Tcl from different apartment». Тогда панель строится здесь
        же, в главном потоке, и у окна нет цикла: панель показывает и
        прячется по вестям, а очередь задач Tk доводится своим `update`.
        Так панель не пропадает совсем; без языка событий Tk (косые черты,
        наведение) она берёт меньше, но видно и жмётся всё.
        """
        main = threading.main_thread().ident
        thread = threading.current_thread()
        if self._root_thread is None:
            self._root_thread = thread
        if threading.get_ident() == main:
            try:
                self._run(started_from_main=True)
            except Exception as error:  # noqa: BLE001
                _ui_line(f"панель не поднялась: {type(error).__name__}: {error}")
            finally:
                self._ready.set()
                # Без цикла окна на этом потоке может остаться само окно панели:
                # оно теперь живёт до конца запуска, как и при цикле.
                self._alive = False
            return
        try:
            self._run()
        except Exception as error:  # noqa: BLE001
            _ui_line(f"панель не поднялась: {type(error).__name__}: {error}")
        finally:
            # Цикл окон кончился (или не начинался): здесь, в потоке, который
            # завёл окно, окна закрываются по-настоящему, а разговор с Tk
            # убирается насовсем. Иначе окно панели остаётся висеть до конца
            # запуска, а панель, поднятая заново в том же процессе, садится к
            # занятому окну.
            try:
                window, root = self._window, self._root
                self._window = None
                if root is not None:
                    self._close_windows(window, root)
                    self._clear_tk(root)
                    # Разговор с Tk держится и в полях панели: если он умрёт
                    # вместе с панелью уже в другом потоке, Tcl рушит процесс.
                    self._root = None
                    self._label = None
                    self._photo = None
            except Exception:  # noqa: BLE001 — остановка уже идёт
                pass
            # Кто ждёт готовности, должен дождаться выхода, а не срока.
            self._ready.set()
            self._tk_cleared.set()

    # --- рисование ----------------------------------------------------------

    def _layout(self) -> dict[str, int]:
        """Высоты строк панели в точках экрана: одна раскладка на все состояния.

        Нижняя полоса с «Автоотправкой» есть и при записи, и на ходу работы:
        человек решает на ходу, ставить ли Enter после текста. Ползунка
        «Обработка ИИ» на панели нет — он остался в коде.

        Верхняя строка (кружок, «Запись — говорите», «Готово», крестик и
        полоса хода), черта, плашка и нижнее поле стоят на одних и тех же
        местах и при записи, и на распознавании, и при обработке. Подпись хода
        на работе идёт отдельной строкой под полосой, и окно под неё не
        растёт: 130 точек во всех видимых состояниях.

        Раньше окно на работе прибавляло 12 точек вверх, а строка состояния
        начиналась на 12 точек выше (`top = pad_y - cap_h`). Вместе с ней
        уезжал вверх крестик: при записи он стоял 16..48, на работе 9..41, то
        есть выше, чем человек к нему привык. А поле подписи на работе
        закрашивалось после кнопок, с 34-й по 44-ю строку на всю ширину, и
        закрашивало нижние 7 точек крестика: он и выходил обрезанным снизу.
        Одна высота и одна линия — это ещё и то, чего ждёт
        `tests/check_layout.py`.
        """
        pad_x = self._spec(_PANEL_PAD_X)
        pad_y = self._spec(_PANEL_PAD_Y)
        content_w = self._spec(_CONTENT_W)
        status_h = max(self._spec(_STATUS_ROW_H), self._spec(_DONE_H) + self._spec(2))
        bar_h = self._spec(_BAR_H)
        # Нижняя часть панели. Считается от низа окна: под плашкой стоит
        # нижнее поле панели. Числа одни на все состояния.
        switch_h = self._spec(_SWITCH_H)
        divider_gap_top = self._spec(_DIVIDER_GAP_TOP)
        divider_gap_bottom = self._spec(_DIVIDER_GAP_BOTTOM)
        bottom = pad_y + status_h + divider_gap_top + divider_gap_bottom + switch_h + pad_y
        switch_top = bottom - pad_y - switch_h
        divider_y = switch_top - divider_gap_bottom
        top = pad_y
        # Полоса хода стоит на линии кнопок: её середина — середина строки без
        # запаса под мягкое пятно. По этой же линии стоят кружок записи,
        # «Готово» и крестик, поэтому кнопки не заходят ни на подпись, ни на
        # поле подписи.
        bar_top = top + max(0, (status_h - self._spec(_STAGE_CLEAR) - bar_h) // 2)
        # Строка подписи хода: на работе под полосой с зазором. Окно под неё
        # не растёт — строка лежит между полосой и плашкой.
        cap_h = self._spec(_WORK_CAPTION_H)
        detail_top = bar_top + bar_h + self._spec(_CAPTION_GAP)
        # Поле подписи кончается там, где начинается крестик: закрашивать его
        # нельзя, иначе он снова выйдет обрезанным снизу.
        detail_right = self._spec(_PANEL_W) - pad_x - self._spec(_ABORT)
        out = {
            "pad_x": pad_x,
            "pad_y": pad_y,
            "content_w": content_w,
            "status_h": status_h,
            "status_top": top,
            # Середина строки состояния: кружок записи стоит по ней.
            "status_cy": top + status_h // 2,
            "body_top": top + status_h,
            "bar_h": bar_h,
            "bar_top": bar_top,
            "progress_top": bar_top,
            "progress_h": bar_h,
            "detail_top": detail_top,
            "detail_h": cap_h - self._spec(1),
            "detail_right": detail_right,
            "caption_h": cap_h,
            "stage1_top": bar_top,
            "stage2_top": bar_top,
            # Черта над плашкой есть в любом видимом состоянии, а не только
            # при записи: на распознавании она пропадала, и низ панели
            # выглядел другим окном.
            "divider_on": 1 if self._state != "idle" else 0,
            "divider_y": divider_y,
            "detail_bottom": switch_top,
            "switch_top": switch_top,
            "switch_h": switch_h,
            # Место полосы хода в строке состояния: от него проверки вёрстки
            # считают, что хвост ступени стоит справа от полосы, а не на ней.
            "track_left": pad_x + self._spec(14) + self._spec(8),
            "track_right": (
                self._spec(_PANEL_W) - pad_x - self._spec(_ABORT)
                - self._spec(_GAP) - self._spec(_DONE_W)
            ),
            "live_top": bottom,
            "live_lines": 0,
            "bottom": bottom,
            # Окно больше не растёт вверх: прибавки нет ни в одном состоянии.
            # Ключ оставлен, потому что по нему считался сдвиг прежних версий.
            "extra_top": 0,
        }
        return out

    def _show_stage2(self) -> bool:
        """Показывать ли ступень обработки.

        Выключенная обработка не имеет хода, и полоса под неё — пустая
        закорючка. Показываем ступень, только если обработка включена или
        уже есть её итог: человек должен увидеть перечёркнутую ступень, когда
        модель не ответила, даже если ползунок успели выключить.
        """
        return self._ai_enabled or self._ai_result is not None

    def _render(self) -> None:
        """Собрать рисунок панели и показать уменьшенным.

        Ошибку Tk здесь гасим не по лени: панель живёт в своём потоке, и
        исключение из него пишется в журнал как поломка всего приложения.
        Окно при этом просто остаётся прежним.
        """
        if self._root is None or self._label is None:
            return
        # Один рисунок за раз: кружок заводит кадр тем же `_render`, и в
        # живом процессе с `update`, и сам себе — без этого рисунки влезают
        # друг в друга, и панель идёт кадр за кадром, пока очередь не кончится.
        if self._rendering:
            return
        self._rendering = True
        try:
            self._render_inner()
        except (tk.TclError, RuntimeError):
            return
        finally:
            self._rendering = False

    def _render_inner(self) -> None:
        pal = self._palette
        fonts = self._fonts
        lay = self._layout()
        w = self._spec(_PANEL_W)
        h = lay["bottom"]
        self._size = (w, h)
        # Окно уже на экране, а размер кадра сменился: низ окна не двигается,
        # верх уходит на `extra_top` вверх. У видимых состояний высота теперь
        # одна (130), прибавки нет и переставлять нечего; переставляется
        # только окно, показанное из простого.
        self._grow_window_up(lay)
        # Подписи этого кадра: где каждая легла. Список собирается заново на
        # каждом рисунке, поэтому в нём нет ни одной чужой или прошлой.
        self._texts = []
        # Подпись хода на этот рисунок ставит `_draw_status_progress`, а пишет
        # её `_caption_frame` в строках подвала. Пока её не поставили, строки
        # подвала пусты.
        self._caption_text = ""

        # Сглаживание рисунка. При смене вида и темы окно не перерисовывается
        # каждый кадр, а мигание точки — кадр за кадром, поэтому крупный
        # рисунок берём для неподвижных кадров и полегче — для анимации.
        ss = _SUPERSAMPLE
        self._ss = ss
        # Подписи не меняются от кадра к кадру, а собирание шрифтов — это
        # чтение файлов с диска. Поэтому шрифты берутся заново, только когда
        # меняются системный масштаб или увеличение рисунка.
        font_key = (self._scale, ss)
        if getattr(self, "_font_key", None) != font_key:
            self._fonts = _fonts(self._scale, ss)
            self._font_key = font_key
        fonts = self._fonts

        # Рисунок с прозрачностью: корпус сам решает, сколько сквозь него видно.
        # Без стекла та же картинка сплющивается в плотную: см. ниже.
        img = self._body_image(w, h, ss)
        img = img.copy()
        d = ImageDraw.Draw(img)
        border = str(pal["border"])

        # Корпус: фон, рамка и свет сверху. Готовый корпус лежит в запасе
        # (`_body_image`): он один и тот же на каждом кадре мигания, и
        # заново его рисовать ни к чему.
        if self._style == "smoke":
            # Кромка идёт по высоте корпуса. Края у корпуса прямые, и полоса
            # стоит прямой: скруглять её было бы не по чему.
            top = lay["pad_y"]
            bottom = h - lay["pad_y"]
            bar_w = max(2, self._spec(3))
            mid = (top + bottom) // 2
            self._accent_bar(d, (0, top, bar_w, mid), str(pal["accent_left"]),
                             top_round=False, bottom_round=False)
            self._accent_bar(d, (0, mid, bar_w, bottom), str(pal["accent_right"]),
                             top_round=False, bottom_round=False)

        # Разделитель между строками и ползунком. Он есть в любом видимом
        # состоянии: при записи, на распознавании и при обработке. На работе
        # окно не растёт, поэтому черта стоит на одном и том же месте экрана.
        if lay.get("divider_on"):
            d.line((lay["pad_x"] * ss, lay["divider_y"] * ss,
                    (w - lay["pad_x"]) * ss, lay["divider_y"] * ss),
                   fill=_rgba(border, 0.55), width=ss)

        # Поле строки подписи хода закрашивается ДО кнопок: иначе оно ложится
        # поверх крестика и режет ему низ. Само поле кончается у левого края
        # крестика (см. `detail_right`), так что места кнопок не касается.
        self._caption_band(d, lay)

        s = ss
        px = lay["pad_x"]

        # Строка состояния: у записи — кружок и «Запись — говорите», у
        # распознавания на её месте — полоса хода с подписью. Место одно и то
        # же, поэтому окно не меняет высоту и не переставляется.
        cx = px
        # «Готово» и «Запись — говорите» стоят в верхней половине строки, там
        # же, где полоса хода: обе занимают одну и ту же строку по высоте.
        # Крестик — по середине всей строки.
        done_cy = lay["progress_top"] + lay["progress_h"] // 2
        done_h = min(self._spec(_DONE_H), lay["progress_h"] + 2 * self._spec(_STAGE_CLEAR))
        title = "Запись — говорите" if self._state == "recording" else ""
        # Середина строки с надписью: у кружка записи и у букв она одна.
        # Раньше кружок шёл по середине строки состояния (37 точек) и выходил
        # на 3 точки ниже букв — это человек и видел. Потом середину считали по
        # всем границам букв, вместе с хвостом «р»: хвост тянет границы вниз, и
        # кружок всё равно вставал ниже строки (34 точки). Теперь он стоит на
        # середине строки без хвостов — там же, где стоят сами буквы (32
        # точки): хвост «р» в счёт не идёт, а ореол и волны считаются от той же
        # середины (см. `_draw_dot`).
        dot_cy = lay["status_cy"]
        if title:
            dot_cy = done_cy
        self._dot_box = None
        if self._state == "recording":
            # Кружок записи рисуется прямо на рисунке: ореол и волны считаются
            # от той же середины, что и буквы надписи.
            slot = self._spec(_DOT_SLOT)
            self._dot_box = self._draw_dot(d, px + slot // 2, dot_cy)
            cx = px + slot + self._spec(4)
        # Подпись записи: место за названием и до «Готово». Оба текста стоят
        # в одной строке и не наезжают друг на друга.
        record_caption: tuple[str, int] | None = None
        if title:
            inner_right = (w - px - self._spec(_ABORT) - self._spec(_GAP)
                           - self._spec(_DONE_W))
            title_w = int(fonts.title[0].getlength(title) / s) + 1
            title_left = cx
            title_right = title_left + title_w
            caption_left = title_right + self._spec(12)
            room = max(self._spec(20), inner_right - caption_left)
            text = self._fit(fonts.small[0], self._record_caption(), room * s)
            self._text(d, title_left * s, done_cy * s, title, fonts.title,
                       str(pal["title"]), "lm")
            record_caption = (text, caption_left)
            if text:
                self._text(d, caption_left * s, done_cy * s, text, fonts.small,
                           mix(str(pal["title"]), str(pal["bg"]), 0.45), "lm")

        # Кнопки справа: крестик у края, «Готово» у него. Обе стоят в верхней
        # половине строки, где полоса: так крестик не заходит на подпись под
        # полосой и не спорит с ползунком, который ниже.
        ax = w - px - self._spec(_ABORT)
        self._hit_abort = (ax, done_cy - self._spec(_ABORT) // 2, ax + self._spec(_ABORT),
                           done_cy + self._spec(_ABORT) // 2)
        active = self._hover_abort or time.monotonic() < self._pressed_abort_until
        bg_a, fg_a, br_a = self._abort_colors(active)
        self._button(d, self._hit_abort, bg_a, fg_a, br_a, self._spec(8))
        self._text(d, (ax + self._spec(_ABORT) // 2) * s, done_cy * s, self._icon, fonts.icon,
                   fg_a, "mm")

        # Ход работы: полоса на месте строки, под ней подпись «распознаю…».
        # При записи хода нет: там своя подпись «Запись 12 сек», она стоит в
        # этой же строке рядом с названием. Полоса рисуется в любом рабочем
        # состоянии, а не только в двух названных: если однажды появится
        # третье, панель не останется с одной плашкой внизу.
        if self._state not in ("idle", "recording"):
            # Полоса кончается там же, где при записи начиналось «Готово»:
            # одинаковый отступ справа и в обоих состояниях одно место.
            right = ax - self._spec(_GAP) - self._spec(_DONE_W)
            self._draw_status_progress(
                d, lay, px, right,
                lay["progress_top"], lay["progress_h"],
                lay["detail_top"],
            )

        if self._state == "recording":
            dx = ax - self._spec(_GAP) - self._spec(_DONE_W)
            self._hit_stop = (dx, done_cy - done_h // 2, dx + self._spec(_DONE_W),
                              done_cy + done_h // 2)
            active = self._hover_stop or time.monotonic() < self._pressed_stop_until
            fill, fg, br, shadow = self._stop_colors(active)
            self._button(d, self._hit_stop, fill, fg, br, self._spec(8), shadow, glow=self._light())
            self._text(d, (dx + self._spec(_DONE_W) // 2) * s, done_cy * s, "Готово",
                       fonts.body, fg, "mm")
        else:
            # Пока идёт распознавание и обработка, «Готово» нет: закончить
            # нечего, остаётся крестик — им работу отменяют.
            self._hit_stop = None

        # Нижняя полоса: «Автоотправка» на левом краю, во всех видимых
        # состояниях — при записи, распознавании и обработке. Ширина — по
        # содержимому (см. ниже); во всю ширину её просили не растягивать.
        # Нажатие меняет `skip_auto_enter()`, и тумблер рисуется тут же,
        # поэтому включить или выключить её можно и на ходу: «передумал или
        # не успел включить».
        #
        # Ползунка «Обработка ИИ» на панели больше нет: человек сказал, что
        # обработка через модель ему не нужна нигде, и просил убрать
        # переключатель с панели. Код обработки жив (`_ai_btn`, `_ai_text`,
        # `_on_toggle_ai`, `ai_state`, ступени и полосы ИИ): вернуть плашку —
        # одна правка здесь. Нажимать в полосе у ИИ нечего, поэтому
        # `_hit_ai` в любом состоянии пуст.
        self._hit_ai = None
        self._bottom_ai_only = False
        self._hit_auto = None
        if self._state != "idle":
            # В простое панель спрятана: плашки нет, и нажимать нечего.
            top = lay["switch_top"]
            sh = lay["switch_h"]
            # Ширина — по содержимому: отступ 6, ползунок _TRACK_W, зазор 7,
            # слово «Автоотправка» мелким шрифтом и отступ 8 справа. Раньше
            # плашка занимала ровно половину полосы (178 точек), и после слова
            # оставалось много пустого места. Левый край прежний.
            face = fonts.small[0]
            text_w = int(_text_size(face, self._auto_enter_btn.text)[0] / s) + 1
            auto_w = (self._spec(6) + self._spec(_TRACK_W) + self._spec(7)
                      + text_w + self._spec(8))
            self._hit_auto = (px, top, px + auto_w, top + sh)
            self._switch(d, self._hit_auto, self._auto_enter_btn, top, sh)

        # Строку подвала подписи закрашивает `_caption_frame`: у него в руках
        # и подпись, и место под неё. Здесь только рисунок корпуса.
        self._caption_frame(d, lay)

        # Хвост рисунка не меняется от кадра к кадру: ползунок, подписи и
        # кружок занимают свою небольшую часть, а остальное — корпус. Поэтому
        # уменьшается только то место, где они стоят, и ложится на готовый
        # уменьшенный корпус: каждый кадр мигания заново уменьшал бы весь
        # рисунок, а это самая дорогая работа. Отсюда и подписи меняются
        # редко, и кадров мигания помещается больше.
        small = self._small_body(w, h)
        box = self._live_box(lay, w, h)
        if box is not None:
            x1, y1, x2, y2 = box
            patch = img.crop((x1 * ss, y1 * ss, x2 * ss, y2 * ss)).resize(
                (x2 - x1, y2 - y1), Image.LANCZOS
            )
            small.paste(patch, (x1, y1), patch)
        else:
            # Полей нет вовсе: кадр целиком из крупного рисунка.
            small = img.resize((w, h), Image.LANCZOS)
        self._image = small
        # Готовую картинку отдаём хранителю: у Tk дешевле уменьшить свою
        # картинку при показе, чем ехать через PIL для каждого кадра точки.
        # Картинка уходит отдельным пятном на прозрачном фоне: сквозь пустые
        # клетки видно то, что за панелью, а край выходит мягким.
        label = self._label
        width, height = self._size
        if label is not None:
            self._set_photo(label, self._shown_image(small))
            # Картинка и место под неё — одного размера. На место при показе
            # окно пересобирается, а картинка в метке своей высоты не знает:
            # с шириной она теряет высоту, и метка выходит тонкой полосой.
            label.place_configure(x=0, y=0, width=width, height=height)
        else:
            self._window.geometry(f"{width}x{height}")
        self._shown_record_caption = self._record_caption() if self._state == "recording" else ""
        self._window_size_changed(apply_geometry=self._state == "idle")

    def _grow_window_up(self, lay: dict[str, int]) -> None:
        """Поставить окну высоту кадра, оставив нижний край на месте.

        У видимых состояний высота одна, поэтому на смене записи и работы окно
        не переставляется вовсе. Сюда приходит только показ из простого: место
        окна берётся заново от нижнего края, и край этот тот же — окно не
        ползёт вниз под панель задач. Пока панель спрятана, переставлять
        нечего: следующим показом окно встанет на место само.
        """
        window = self._window
        if window is None or self._label is None or not self._window_shown:
            return
        if self._drag_active:
            return
        width, height = self._size
        try:
            shown_w, shown_h = window.winfo_width(), window.winfo_height()
            x, bottom = window.winfo_rootx(), window.winfo_rooty() + shown_h
        except tk.TclError:
            return
        if (shown_w, shown_h) == (width, height):
            return
        y = bottom - height
        window.geometry(f"{width}x{height}+{x}+{y}")
        self._shown_box = (x, y, width, height)

    def _set_photo(self, label: tk.Label, shown: Image.Image) -> None:
        """Показать картинку в метке, не оставляя за собой место в Tk.

        Каждый кадр мигания — это новая картинка для Tk. Обычный путь из
        Pillow даёт ей имя вида `pyimage1`, и после замены такая картинка
        остаётся в Tk навсегда: за час записи их набираются тысячи, и Tk
        застревает в поиске места под новые. Поэтому прежняя картинка
        стирается здесь же, в тот же миг, — в Tk всегда одна картинка панели.

        Назвать картинку своим именем нельзя, и это дорого обошлось: под одним
        и тем же именем Tk заводит новую картинку и стирает прежнюю, а уборка
        прежней ссылки стирает уже новую. Метка остаётся с именем, которого в
        Tk нет: `image "<имя>" doesn't exist`, нутро пустое, и на экране
        вместо панели виден чёрный прямоугольник. Поэтому имя даёт сам Tk, а
        прежняя картинка стирается по своему имени — оно у каждой своё.

        Покадровый рисунок нужен и снаружи — им снимают панель для проверки.
        Он кладётся в поле `_frame_image` и меняется вместе с картинкой в Tk:
        снимок берёт кадр из него (Tk у полупрозрачной картинки свою копию
        наружу не отдаёт, а снимок экрана отдаёт на этой машине пустоту).
        """
        previous = str(self._photo) if self._photo is not None else ""
        image = ImageTk.PhotoImage(shown, master=label)
        label.configure(image=image)
        self._photo = image
        # Прежняя картинка стирается по своему имени, и только после того, как
        # метка взяла новую: иначе Tk остаётся с двумя и больше картинками
        # панели и за час записи забивается ими.
        if previous:
            try:
                label.tk.call("image", "delete", previous)
            except tk.TclError:
                pass
        # Та же надпись, что ушла слоем на рисунок: снимки и проверки берут
        # её отсюда, а не с экрана — Tk у полупрозрачной картинки свою копию
        # наружу не отдаёт, а снимок экрана отдаёт на этой машине пустоту.
        self._frame_image = shown.copy()

    def _small_body(self, w: int, h: int) -> Image.Image:
        """Корпус панели в размере окна, готовый под рисунок кадра.

        Собирается заново только при смене размера, вида, темы или прозрачности
        окна: всё остальное на кадре — это ползунок, подписи и кружок, и они
        берутся из крупного рисунка `_live_box` отдельно.

        Только корпус, без светлых полос внутри. Раньше всё место построчных
        надписей уменьшалось и вклеивалось поверх — выходило сплошным. Полосы
        увеличивала обратно та же вставка, и в промежутках между строк
        оставались полупрозрачные точки: сквозь них просвечивало то, что за
        панелью, и стыки строк выходили смазанными.
        """
        key = (int(w), int(h), self._style, id(self._palette), self._glass.mode)
        stored = getattr(self, "_small_cache", None)
        if stored is not None and stored[0] == key:
            return stored[1].copy()
        body = self._body_image(w, h, _SUPERSAMPLE)
        small = body.resize((w, h), Image.LANCZOS).copy()
        self._small_cache = (key, small)
        return small.copy()

    def _live_box(self, lay: dict[str, int], w: int, h: int) -> tuple[int, int, int, int] | None:
        """Место рисунка, которое в кадре меняется: всё, кроме полей по краям.

        Корпус, рамка и свет сверху не меняются от кадра к кадру, и это лишь
        кромка: поле со всех сторон. Всё, что внутри, — надписи, полоса,
        ползунок и кружок — берётся из крупного рисунка: так у панели нет
        места, где стык смазывается, а надписи все идут одним путём, с одним
        сглаживанием.
        """
        pad = max(1, lay["pad_y"] // 2)
        top, left = pad, pad
        bottom, right = int(h) - pad, int(w) - pad
        if bottom - top <= 0 or right - left <= 0:
            return None
        return (left, top, right, bottom)

    def _body_image(self, w: int, h: int, ss: int) -> Image.Image:
        """Корпус панели: фон, рамка и свет сверху — готовым рисунком.

        Это то, что не меняется от кадра к кадру: меняются мелкие подписи,
        ползунок и кружок. Запас пересобирается, только когда меняются
        размер, вид, тема или увеличение рисунка. Иначе каждый кадр мигания
        заново рисовал бы корпус через полотно размером во всю панель, а это
        самая дорогая часть рисунка.
        """
        key = (int(w), int(h), int(ss), self._style, id(self._palette),
               self._glass.mode)
        stored = getattr(self, "_body_cache", None)
        if stored is not None and stored[0] == key:
            return stored[1]
        pal = self._palette
        bg = str(pal["bg"])
        border = str(pal["border"])
        radius = self._spec(_RADIUS)
        r2 = radius * ss
        w2 = w * ss
        h2 = max(1, h) * ss
        img = Image.new("RGBA", (w * ss, h2), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        body = _hex_rgba(bg) if self._glass.mode == "alpha" else (*_hex_rgba(bg)[:3], 255)
        corners = (0, 0, w2 - 1, h2 - 1)
        if r2 > 0:
            d.rounded_rectangle(corners, radius=r2, fill=body)
        else:
            # Края прямые: при нулевом скруглении Pillow рисует углы срезанными.
            d.rectangle(corners, fill=body)
        # Свет сверху: полупрозрачная полоса от верха корпуса. Заливать её
        # непрозрачным цветом нельзя — панель вышла бы двухцветной.
        overlay = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        glow_box = (2 * ss, ss, w2 - 2 * ss, int(h2 / 2.2))
        glow = _rgba(str(pal.get("top_glow", bg)), 0.5)
        if r2 > 0:
            od.rounded_rectangle(glow_box, radius=max(2, r2 - 2 * ss), fill=glow)
        else:
            od.rectangle(glow_box, fill=glow)
        img.paste(overlay, (0, 0), overlay)
        if r2 > 0:
            d.rounded_rectangle(corners, radius=r2, outline=border, width=ss)
        else:
            d.rectangle(corners, outline=border, width=ss)
        self._body_cache = (key, img)
        return img

    def _window_color(self) -> str:
        """Плотный цвет окна под рисунком: старший цвет панели.

        Tk умеет только такой цвет, а он нужен для подложки: без стекла —
        под непрозрачным рисунком, со стеклом — чтобы хорошо читались буквы.
        """
        return _solid(str(self._palette.get("bg", "#000000")))

    def _shown_image(self, image: Image.Image) -> Image.Image:
        """Картинка для показа: со стеклом — с прозрачностью, без него — плотная.

        Прозрачные клетки у стекла пропадают сами: окно под ними видно
        насквозь. Без стекла Tk вывел бы их чёрными, поэтому запасной путь
        сплющивает рисунок на свой же плотный фон — ровно как раньше.

        В простом окне без прозрачности рисунок всегда плотный: светлых
        полос и слоёв с альфой там толком не вышло, и полупрозрачные клетки
        поверх плотного поля окна расходятся по цвету с панелью — строка
        выходит мыльной. На экране при этом ничего не меняется: сплющивание
        даёт ровно то, что показало бы окно само.
        """
        if self._glass.ok and self._glass.mode == "alpha":
            return image
        # Окно плотное: рисунок кладётся на поле панели, и картинка уходит в
        # окно в размере экрана. Иначе Tk сам уменьшает её при показе со всей
        # накопленной прозрачностью, и по панели идут клетчатые полосы и
        # смазанные стыки строк. Итог совпадает с тем, что окно показало бы
        # само, а буквы ложатся той же резкой клеткой, что и на панели.
        solid = Image.new("RGB", image.size, _solid(str(self._palette.get("bg", "#000000"))))
        solid.paste(image, (0, 0), image if image.mode == "RGBA" else None)
        return solid

    def _fit_window(self, width: int, height: int) -> None:
        """Поставить окну размер картинки и убрать с него полосу прокрутки.

        Ширину окна Tk считает по-своему и бывает на 17 точек уже картинки:
        правый край рисунка тогда срезан, а по краю видно серую полосу
        прокрутки. Полосу прячет сам Tk, оставляя запас у окна без рамки;
        запас убираем, пока окно ещё не на экране, — иначе полоска успеет
        мелькнуть.
        """
        if self._window is None:
            return
        self._window.geometry(f"{width}x{height}")


    def _window_size_changed(self, *, apply_geometry: bool) -> None:
        if self._window is None:
            return
        self._window.update_idletasks()
        if self._state != "idle" and apply_geometry:
            self._reposition()

    def _draw_progress(self, d: ImageDraw.ImageDraw, lay: dict[str, int]) -> None:
        """Ступени хода работы на своём месте: распознавание и, если есть, ИИ.

        Строка состояния теперь рисует ход сама (`_draw_status_progress`):
        полоса стоит на месте записи. Этот вход оставлен, чтобы зов прежнего
        кода не падал, — он рисует ту же полосу.
        """
        px = lay["pad_x"]
        right = px + lay["content_w"]
        self._draw_status_progress(
            d, lay, px, right,
            lay["progress_top"], lay["progress_h"],
            lay["detail_top"],
        )

    def _draw_status_progress(
        self,
        d: ImageDraw.ImageDraw,
        lay: dict[str, int],
        left: int,
        right: int,
        bar_top: int,
        bar_h: int,
        text_top: int,
    ) -> None:
        """Полоса хода и подпись хода: полоса — в строке состояния.

        Полоса тянется от левого края до крестика: места в строке столько же,
        сколько было у подписи «Запись — говорите» и «Готово» вместе. Под ней
        — мелкая подпись «распознаю… 12 сек · ~8 сек осталось»: при работе
        окно под неё вырастает вверх (см. `_layout`), при записи подпись стоит
        в этой же строке справа от «Запись» и говорит «Запись 12 сек».

        Ступень одна: во время распознавания полоса показывает его ход, во
        время обработки — ход ИИ; готовое отмечается словом справа. Полоса
        прежняя: тот же лоток, та же заливка с пятном на конце и бегущим
        отсветом — без неё ход не видно вовсе.
        """
        s = self._ss
        pal = self._palette
        fonts = self._fonts
        # Подпись хода: чуть светлее половины, чтобы читалась на тёмном поле.
        # Раньше она сливалась с панелью, и полосу с подписью было не видно.
        caption_color = mix(str(pal["title"]), str(pal["bg"]), 0.35)
        if self._state == "processing":
            value = self._ai_shown if self._ai_shown > 0 else self._shown
            failed = self._ai_result is False
            done = self._ai_result is True
            doc = True
            tail = "готово" if done else ("без обработки" if failed else "")
        else:
            value = self._shown
            failed = False
            done = self._transcribe_done
            doc = False
            tail = "распознано" if done else ""
        # Подложка под хвост: справа от полосы хвост стоит на том же поле, что
        # и вся строка. Без неё в клетках под ним видна подложка корпуса —
        # светлая полоса, от которой хвост читается грязным.
        if tail:
            tail_x = left + self._spec(14) + self._spec(8) + max(
                self._spec(40), right - left - self._spec(14) - self._spec(8)
                - self._stage_tail_width(tail))
            d.rectangle((tail_x * s, bar_top * s,
                         (right + self._spec(4)) * s, (bar_top + bar_h) * s),
                        fill=_rgba(str(pal["bg"]), 1.0))
        self._stage(
            d, left, bar_top, max(self._spec(40), right - left), bar_h,
            "ai" if self._state == "processing" else "1",
            value, {"active": True, "done": done, "failed": failed, "doc": doc},
            tail,
        )
        # Подпись хода: строка, место, цвет и сколько ей отдано ширины. Она
        # не заходит под крестик: он висит в верхней половине строки и не
        # мешает, но длинная подпись под ним читалась бы хуже — поэтому
        # кончается раньше. Слишком длинная подпись ужимается по словам, а не
        # обрезается посреди слова.
        text = self._detail or ("распознаю…" if self._state == "transcribing" else "обрабатываю…")
        color = caption_color
        limit = right - left - self._spec(_ABORT) + self._spec(4)
        face = fonts.small[0]
        self._caption_text = self._fit(face, text, max(self._spec(40), limit) * s)
        self._caption_at = (left, text_top)
        self._caption_color = color

    def _stage_tail_width(self, tail: str) -> int:
        """Сколько точек занимает хвост ступени справа от полосы."""
        if not tail:
            return 0
        face = self._fonts.tiny[0]
        return int(_text_size(face, tail)[0] / self._ss) + self._spec(8)

    def _stage(
        self,
        d: ImageDraw.ImageDraw,
        px: int,
        top: int,
        width: int,
        height: int,
        mark: str,
        value: float,
        mode: dict[str, bool],
        tail: str,
    ) -> None:
        """Одна ступень: метка, полоса, подпись справа. Середина у ряда одна."""
        s = self._ss
        pal = self._palette
        fonts = self._fonts
        active = bool(mode.get("active"))
        done = bool(mode.get("done"))
        failed = bool(mode.get("failed"))
        doc = bool(mode.get("doc", False))
        frac = max(0.0, min(1.0, float(value) if active else 0.0))
        if done:
            frac = 1.0

        mark_box = self._spec(14)
        gap = self._spec(8)
        bar_x = px + mark_box + gap
        cy = top + height // 2
        tail_w = self._stage_tail_width(tail)
        bar_w = max(self._spec(40), width - mark_box - gap - tail_w)

        # Метка ступени: квадрат с числом у первой, ромб у второй. В работе
        # и у перечёркнутой — одинаковое место и одинаковый размер.
        if mark == "1" or failed:
            _rounded(d, (px * s, (cy - mark_box // 2) * s, (px + mark_box) * s,
                         (cy + mark_box // 2) * s), self._spec(4) * s,
                     fill=str(pal["stage_mark"]))
            self._text(d, (px * s) + (mark_box * s) // 2, cy * s,
                       "\u2715" if failed else mark, fonts.tiny,
                       str(pal["dot"]) if failed else str(pal["title"]), "mm")
        else:
            # Ромб у включённой ступени яркий, у невключённой — того же цвета,
            # что её полоса: он часть метки, а не реклама впереди.
            diamond = self._diamond(mark_box, str(pal["stage_mark"]) if active
                                    else str(pal["bar_bg"]))
            if diamond is not None:
                side = diamond.size[0]
                d._image.paste(diamond, (int((px + (mark_box * s - side) / 2)),
                                         int(cy * s - side / 2)), diamond)

        # Полоса: лоток, заливка и мягкое пятно у её конца. Отсвет бежит,
        # только пока ступень идёт: собранная ступень не должна звать.
        #
        # Лоток и заливка — плоские: скругляются только края полосы, а тело
        # рисуется прямоугольником. Скруглённый прямоугольник на половине
        # долей выходит с прозрачной жилой под верхней гранью на всю длину
        # полосы, и она видна клетчатой полосой.
        radius = height * s // 2
        # Лоток: чуть светлее поля корпуса, иначе пустая часть полосы сливается
        # с панелью, и ход виден одной короткой заливкой — человек говорит
        # «прогресс бара нету». Тот же цвет у обоих концов: лоток читается
        # полосой целиком, а заливка — тем, что по ней уже прошло.
        # Смешение заметнее прежнего (было 0,55): при 0,8 лоток уходит от поля
        # панели на 20 с лишним единиц по каждой из трёх красок, а с прежним
        # он читался «чёрной подложкой».
        trough = mix(str(pal["bar_bg"]), str(pal["border"]), 0.8)
        _rounded(d, (bar_x * s, top * s, (bar_x + bar_w) * s, (top + height) * s),
                 radius, fill=trough)
        d.rectangle((bar_x * s, (top + 1) * s, (bar_x + bar_w) * s,
                     (top + height - 1) * s),
                    fill=trough)
        fill_w = max(height, frac * bar_w) if frac > 0 else 0.0
        bar_color = self._doc_color() if doc else self._bar_color(
            fraction=frac, done=done, failed=failed)
        if fill_w:
            # Пятно лежит на лотке, заливка — поверх: иначе ореол закрасил бы
            # конец полосы и она оборвалась бы на просвет. Заливка начинается
            # вплотную к лотку и кончается ровно долей: без пятна и без
            # заглушки по краям оба конца выглядят одинаково.
            spot, at = self._stage_glow(
                int(bar_x + fill_w - height // 2), int(cy),
                height // 2 + self._spec(3), str(pal["bar_halo"]), 0.42,
            )
            d._image.paste(spot, at, spot)
            _rounded(d, (bar_x * s, top * s, (bar_x + fill_w) * s, (top + height) * s),
                     radius, fill=bar_color)
            body_left = bar_x + (height // 2 if fill_w > height else 0)
            body_right = bar_x + fill_w - (height // 2 if fill_w > height else 0)
            if body_right > body_left:
                d.rectangle((body_left * s, (top + 1) * s, body_right * s,
                             (top + height - 1) * s),
                            fill=bar_color)
            if doc and fill_w > height:
                self._sheen(d, bar_x, top, fill_w, height, self._spec(_SHEEN_STRIP))
        if tail:
            tx = bar_x + bar_w + self._spec(8)
            face = fonts.tiny[0]
            box = face.getbbox(tail, anchor="lm")
            # tx и cy — уже в точках экрана, а bbox шрифта — в клетках
            # крупного рисунка. Делится пополам только bbox: раньше делилась
            # вся сумма, и место хвоста уезжало влево-вверх вдвое (x 224 → 110).
            self._tail = (
                tail,
                (int(round(tx + box[0] / s)), int(round(cy + box[1] / s)),
                 int(round(tx + box[2] / s)), int(round(cy + box[3] / s))),
            )
            self._text(d, tx * s, cy * s, tail, fonts.tiny,
                       str(pal["dot"]) if failed else str(pal["title"]), "lm")
        else:
            self._tail = ("", (0, 0, 0, 0))

    def _doc_color(self) -> str:
        """Цвет второй ступени: узнаётся по цвету, без чтения подписи."""
        pal = self._palette
        return mix(str(pal["bar_fill"]), str(pal.get("dot", pal["bar_fill"])), 0.28)

    def _bar_color(self, *, fraction: float, done: bool, failed: bool) -> str:
        """Цвет заливки: две ступени узнаются по цвету, а не по подписи."""
        pal = self._palette
        if failed:
            return mix(str(pal["bar_fill"]), str(pal["dot"]), 0.55)
        if done:
            return str(pal["bar_fill"])
        start = str(pal["bar_fill"])
        end = str(pal.get("bar_fill_end", pal["bar_fill"]))
        return mix(start, end, min(1.0, max(0.0, fraction)))

    def _sheen(
        self,
        d: ImageDraw.ImageDraw,
        bar_x: int,
        top: int,
        fill_w: int,
        height: int,
        strip: int,
    ) -> None:
        """Бегущий отсвет по заливке: движение видно, даже когда доля стоит.

        Свет идёт от начала заливки к концу мягкой волной: слой с
        прозрачностью, поэтому отсвет не спорит с цветом полосы.
        """
        s = self._ss
        if fill_w <= height:
            return
        elapsed = time.monotonic() - self._bar_started
        x = (elapsed % _SHEEN_MS) / _SHEEN_MS
        head = bar_x + int(x * (fill_w + strip)) - strip
        if head + strip <= bar_x or head - strip >= bar_x + fill_w:
            return
        left = max(bar_x + 1, head - strip)
        right = min(bar_x + fill_w - 1, head + strip)
        if right - left < 2:
            return
        wave = Image.new(
            "RGBA", ((right - left) * s, height * s), (0, 0, 0, 0)
        )
        wd = ImageDraw.Draw(wave)
        steps = 8
        for i in range(steps):
            k = i / (steps - 1)
            a = math.sin(k * math.pi) ** 2
            x0 = (left - bar_x + int(k * (right - left))) * s
            x1 = (left - bar_x + int((k + 1) * (right - left))) * s + 1
            wd.rectangle((x0, 0, x1, height * s), fill=_rgba("#ffffff", 0.30 * a))
        d._image.paste(wave, (left * s, int(top * s)), wave)

    def _glow_disc(
        self, d: ImageDraw.ImageDraw, cx: int, cy: int, radius: int, color: str
    ) -> None:
        """Круг с мягким краем: три круга, от светлого к фону.

        Прозрачности у рисунка панели нет, поэтому мягкость даёт не альфа,
        а ступени цвета. Крупный рисунок при уменьшении размывает их в
        ровное свечение.
        """
        s = self._ss
        bg = str(self._palette["bg"])
        for _k, r, color_here in self._disc_rings(radius, color):
            d.ellipse(((cx - r) * s, (cy - r) * s, (cx + r) * s, (cy + r) * s),
                      fill=color_here)

    def _stage_glow(self, cx: int, cy: int, radius: int, color: str,
                    alpha: float) -> tuple[Image.Image, tuple[int, int]]:
        """Мягкое пятно у конца полосы: слой с прозрачностью и место для него.

        Ступенями цвета мягкость не выходит: на тёмном фоне видны кольца, и
        пятно выглядит наклейкой. Отдельный слой гасится альфой ровно.
        """
        s = self._ss
        side = (radius * 2 + 2) * s
        img = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        gd = ImageDraw.Draw(img)
        c = side / 2
        for scale, k in ((1.0, 0.14), (0.84, 0.22), (0.66, 0.32), (0.46, 0.5)):
            rr = radius * scale * s
            gd.ellipse((c - rr, c - rr, c + rr, c + rr),
                       fill=_rgba(color, alpha * k))
        return img, (int((cx - radius - 1) * s), int((cy - radius - 1) * s))

    def _disc_rings(self, radius: int, color: str, bg: str = ""):
        base = bg or str(self._palette["bg"])
        for k, scale in ((0.55, 1.0), (0.28, 0.74), (0.14, 0.48)):
            yield k, max(1, int(radius * scale)), mix(base, color, k)

    def _glow_disc_image(self, size: int, color: str) -> Image.Image:
        """То же пятно отдельной картинкой: его надо класть поверх лотка."""
        s = self._ss
        side = size * s
        img = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        gd = ImageDraw.Draw(img)
        c = side / 2
        # Фон, на который ляжет пятно, — лоток полосы, а не корпус панели.
        for _k, r, color_here in self._disc_rings(
            size // 2, color, str(self._palette["bar_bg"])
        ):
            rr = r * s
            gd.ellipse((c - rr, c - rr, c + rr, c + rr), fill=color_here)
        return img

    def _diamond(self, size: int, color: str) -> Image.Image | None:
        """Метка второй ступени: ромб, как знак ИИ."""
        s = self._ss
        side = size * s
        if side <= 4:
            return None
        img = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        dd = ImageDraw.Draw(img)
        pad = 2 * s
        dd.polygon(
            [(side / 2, pad), (side - pad, side / 2), (side / 2, side - pad), (pad, side / 2)],
            fill=color,
        )
        return img

    def _accent_bar(
        self,
        d: ImageDraw.ImageDraw,
        box: tuple[int, int, int, int],
        color: str,
        *,
        top_round: bool,
        bottom_round: bool,
    ) -> None:
        """Цветная кромка у левого края «дымчатого» вида.

        Прямоугольник по краю панели накрывал бы её собственное скругление
        прямоугольным углом. Поэтому наружные углы кромки повторяют радиус
        корпуса, а внутренние остаются прямыми.
        """
        s = self._ss
        x1, y1, x2, y2 = box
        x1, y1, x2, y2 = x1 * s, y1 * s, x2 * s, y2 * s
        outer = 20 * s
        shape = Image.new("RGBA", (int(x2 - x1) + outer * 2, int(y2 - y1) + outer * 2), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shape)
        sd.rounded_rectangle(
            (outer, outer, outer + (x2 - x1), outer + (y2 - y1)),
            radius=outer,
            fill=color,
        )
        # Запятки: скругление остаётся на наружных углах, внутренние обрезаем.
        sd.rectangle((outer * 2, outer, outer * 2 + (x2 - x1), outer + (y2 - y1)), fill=(0, 0, 0, 0))
        sd.rectangle((0, 0, outer * 2, outer * 2), fill=(0, 0, 0, 0))
        sd.rectangle((0, outer + (y2 - y1), outer * 2, outer * 2 + (y2 - y1)), fill=(0, 0, 0, 0))
        if not top_round:
            sd.rectangle((outer, 0, outer * 2, outer * 2), fill=color)
        if not bottom_round:
            sd.rectangle((outer, outer + (y2 - y1), outer * 2, outer * 2 + (y2 - y1)), fill=color)
        sprite = shape.crop((outer, outer, outer + int(x2 - x1), outer + int(y2 - y1)))
        base = d._image if hasattr(d, "_image") else None
        if base is not None:
            base.paste(sprite, (int(x1), int(y1)), sprite)
        else:  # запасной путь: без прозрачности углы будут прямоугольными
            d.rounded_rectangle(box, radius=outer, fill=color)

    def _button(
        self,
        d: ImageDraw.ImageDraw,
        box: tuple[int, int, int, int],
        fill: str,
        fg: str,
        border: str,
        radius: int,
        shadow: str = "",
        glow: bool = False,
    ) -> None:
        s = self._ss
        x1, y1, x2, y2 = box
        x1, y1, x2, y2 = x1 * s, y1 * s, x2 * s, y2 * s
        _rounded(d, (x1, y1, x2, y2), radius * s, fill=fill, outline=border, width=s)
        # Мягкий свет сверху: полоса в десять процентов светлее заливки.
        _rounded(d, (x1 + 2 * s, y1 + s, x2 - 2 * s, y1 + (y2 - y1) // 2),
                 max(2, radius - 2) * s, fill=mix(fill, "#ffffff", 0.10))

    def _switch(
        self,
        d: ImageDraw.ImageDraw,
        box: tuple[int, int, int, int],
        state: _SwitchState,
        top: int,
        height: int,
    ) -> None:
        s = self._ss
        x1, _, x2, _ = box
        colors = self._switch_colors(state.secondary, state.progress, state.hover)
        y1 = top * s
        y2 = (top + height) * s
        _rounded(d, (x1 * s, y1, x2 * s, y2), (height * s) // 2,
                 fill=colors["bg"], outline=colors["border"], width=s)
        track_w = self._spec(_TRACK_W)
        track_h = self._spec(_TRACK_H)
        pad = self._spec(_TRACK_PAD)
        knob = self._spec(_KNOB)
        left = x1 + self._spec(6)
        # Узкая плашка: ползунок и подпись не влезают рядом — надпись уходит
        # вниз, а внутри плашки остаётся только ползунок. Иначе надпись
        # срезалась бы краем плашки и наехала бы на соседнюю.
        inner = x2 - left - self._spec(6)
        between = self._spec(7)
        text_w = inner - track_w - between
        if text_w < self._spec(56):
            # Узкая плашка: подпись рядом с ползунком срезалась бы краем и
            # наехала бы на соседнюю плашку. Тогда ползунок ужимается до
            # своей высоты, а если и так тесно — подписи в плашке нет.
            track_w = min(track_w, inner)
        stack = text_w < self._spec(56)
        ty1 = top + (height - track_h) // 2
        ty2 = ty1 + track_h
        if state.progress > 0.05:
            g = max(1, self._spec(2))
            _rounded(
                d,
                ((left - g) * s, (ty1 - g) * s, (left + track_w + g) * s, (ty2 + g) * s),
                (track_h + 2 * g) * s // 2,
                fill=mix(colors["bg"], colors["track"], 0.30 * state.progress),
            )
        _rounded(d, (left * s, ty1 * s, (left + track_w) * s, ty2 * s),
                 track_h * s // 2, fill=colors["track"])
        travel = track_w - knob - pad * 2
        kx = left + pad + travel * state.progress
        d.ellipse(
            (kx * s, (ty1 + pad) * s, (kx + knob) * s, (ty2 - pad) * s),
            fill=colors["knob"],
        )
        if not stack:
            self._text(
                d,
                (left + track_w + between) * s,
                (top + height / 2) * s,
                state.text,
                self._fonts.small,
                colors["fg"],
                "lm",
                max_width=text_w * s,
            )

    def _draw_dot(
        self,
        d: ImageDraw.ImageDraw,
        center_x: int,
        center_y: int,
    ) -> tuple[int, int, int, int]:
        """Кружок записи прямо на рисунке: мигает, выпускает волны и ореол.

        Раньше кружок лежал отдельным слоем и накладывался на картинку. Слой
        занимал 20 точек, а кружок в нём — середину: пустой верх слоя и
        сдвигал кружок выше строки. Здесь каждая окружность рисуется в своих
        координатах от центра строки, поэтому съехать ей некуда.

        Мерцает он в двух ритмах: частое и плавное — у самого кружка, редкая
        и заметная волна — кольцом вокруг. Время мерцания считает свой таймер
        от начала мигания, а не приход данных: поэтому мерцание не застывает,
        даже когда на панель не приходит ни одной вести.

        Возвращает место, которое кружок занял на панели: и сам кружок, и
        волны вокруг него. По нему видно, что буквы подписи он не задевает.
        """
        pal = self._palette
        s = self._ss
        scale = self._spec(1) * self._ss  # точка на экране в клетках рисунка
        cxl, cyl = center_x * s, center_y * s
        # Самая широкая окружность кружка: ореол вокруг самого кружка и волны
        # вокруг него. Место кружка на панели считается по ней.
        halo = 9.0 * scale
        wave_max = 12.0 * scale
        elapsed = time.monotonic() - self._pulse_started
        beat = (elapsed % _PULSE_BEAT_S) / _PULSE_BEAT_S
        # Частое мерцание: дважды в секунду, плавно в обе стороны, без рывков.
        breath = (elapsed * _BLINK_HZ) % 1.0
        breath = breath * breath * (3 - 2 * breath)
        wave_alpha = float(pal["dot_glow_alpha"])
        # Волны от редкого чуть-чуть: пунктирными ободками их не видно — на
        # уменьшении они выходят точечными, а не кольцами. Поэтому круг
        # гаснет и разгорается одним ободком и частым мерцанием.
        for shift in (0.0, 0.5):
            t = (beat + shift) % 1.0
            radius = (3 + 9 * math.sqrt(t)) * scale
            alpha = (1 - t) ** 2 * wave_alpha
            if alpha <= 0.01:
                continue
            d.ellipse((cxl - radius, cyl - radius, cxl + radius, cyl + radius),
                      outline=_rgba(str(pal["dot_wave"]), alpha), width=s)
        # Та самая частота: яркость ходит между полной и тихой, и тише всего
        # — на четверть. Не в ноль: кружок видно всегда, но видно и то, что
        # он живёт. Гаснет оно заметно лишь потому, что кадров много и путь
        # складывается целиком, а не потому, что каждый кадр тёмный.
        lit = 1.0 - _BLINK_FADE * breath
        self._draw_count += 1
        core = 5 * scale
        # Редкий такт тоже живёт: вспышка в начале такта и плавное угасание.
        if beat < _PULSE_PEAK_MS / 1000:
            pulse = 1.0
        else:
            pulse = max(0.45, 1.0 - 0.55 * (beat - 0.11) / 0.89)
        # Сам кружок гаснет к тихой ступени; ореол тоже слабеет, но его
        # прозрачность — по альфе, ровно, без зубцов и ступеней.
        core_color = mix(str(pal["dot"]), str(pal["bg"]), (1 - lit) * 0.72)
        glow = min(1.0, 0.5 * lit * pulse * wave_alpha)
        d.ellipse((cxl - halo, cyl - halo, cxl + halo, cyl + halo),
                  fill=_rgba(str(pal["dot_glow"]), glow))
        d.ellipse((cxl - core, cyl - core, cxl + core, cyl + core),
                  fill=_rgba(core_color, 1.0))
        reach = max(halo, wave_max)
        point = self._spec(1)
        outer = int(reach / s) + 1
        return (
            center_x - outer, center_y - outer,
            center_x + outer, center_y + outer,
        )

    def _caption_band(self, d: ImageDraw.ImageDraw, lay: dict[str, int]) -> None:
        """Поле строки подвала: закрасить до кнопок, не трогая их места.

        Строка закрашивается полем корпуса построчно — панель здесь сплошная.
        Без этого в промежутке между полосой и подписью лежали полупрозрачные
        точки уменьшенного корпуса, и в них просвечивала подпись прошлого
        кадра.

        Цвет поля берётся у самого кадра, построчно: у панели есть свет
        сверху, и поле в верхней половине светлее нижнего. Раньше строка
        заливалась общим цветом фона и ложилась тёмной полосой поперёк панели.

        Закрашивается только до левого края крестика (`detail_right`). Раньше
        поле шло на всю ширину и рисовалось после кнопок: строки 34..44
        закрашивали нижние 7 точек крестика, и он выходил обрезанным снизу.
        """
        if lay.get("detail_h", 0) <= 0:
            return
        s = self._ss
        w = self._spec(_PANEL_W)
        frame = getattr(d, "_image", None)
        top = lay["detail_top"]
        right = lay.get("detail_right", w)
        for row in range(top, top + lay["detail_h"]):
            if frame is not None:
                field = frame.getpixel((w // 2 * s, row * s))
            else:
                field = _rgba(str(self._palette["bg"]), 1.0)
            d.rectangle((0, row * s, right * s, (row + 1) * s), fill=field)

    def _caption_frame(self, d: ImageDraw.ImageDraw, lay: dict[str, int]) -> None:
        """Строка подвала: подпись хода и хвост ступени.

        Поле строки закрашивает `_caption_band` — до кнопок, чтобы не задеть
        крестик. Здесь только сами буквы: они пишутся тем же путём, что и
        остальные надписи (`_text`), слоем на прозрачном фоне, который собран
        по крупному рисунку и уменьшен вместе с ним. Подпись пишется сюда же, а
        не отдельной вставкой после уменьшения: тогда у неё и у остальных
        надписей одно сглаживание.

        Где легли буквы, помечается в `_texts`: по этим местам проверки вёрстки
        ищут наезды и выход за окно. Место записывается в точках экрана — в
        тех же, в каких измеряется окно: рисунок больше окна ровно во столько
        раз, во сколько панель крупнее макета.
        Если подписи нет, строки нет и закрашивать нечего: при записи подпись
        стоит в строке состояния, а окно под пустую строку не держится.
        """
        if self._state in ("idle", "recording"):
            return
        s = self._ss
        # Всё, что легло на крупный рисунок после раздачи долей (полосы,
        # подписи), уменьшается вместе с ним: стирать здесь нечего, записи о
        # подписях прошлого кадра тоже не годятся. Отсюда новый список.
        self._texts = []
        if getattr(self, "_caption_text", ""):
            left, top = self._caption_at
            self._text(d, left * s, top * s, self._caption_text, self._fonts.small,
                       self._caption_color, "la")
        # Хвост ступени и его место на панели: по ним проверки видят, что он не
        # наехал на крестик и на верхнюю строку.
        tail = getattr(self, "_tail", ("", (0, 0)))
        if tail[0]:
            self._texts.append((tail[0], tail[1]))

    def _text(
        self,
        d: ImageDraw.ImageDraw,
        x: float,
        y: float,
        text: str,
        font: tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, int],
        color: str,
        anchor: str = "la",
        max_width: int | None = None,
    ) -> None:
        """Подпись прямо на рисунке панели.

        Буквы пишутся в крупный рисунок и уменьшаются вместе с ним — тем же
        путём, что и формы панели. Так у них то же сглаживание, что у
        остального, и они не читаются наклейкой.

        Где лечь подписи, считается по её границам: по этим числам проверки
        вёрстки ищут наезды и выход за окно. Числа в точках экрана, как у
        окна, а не в клетках крупного рисунка.
        """
        if not text:
            return
        face, _size = font
        if max_width is not None:
            text = self._fit(face, text, max_width)
        left, top, right, bottom = face.getbbox(text, anchor=anchor)
        # Где подпись легла на панели: по этим числам проверки вёрстки
        # смотрят, что она не вылезла за окно и не наехала на соседнюю.
        # Числа в точках экрана, как у окна, а не в клетках крупного рисунка.
        scale = self._ss
        box = (int(round((x + left) / scale)), int(round((y + top) / scale)),
               int(round((x + right) / scale)), int(round((y + bottom) / scale)))
        self._texts.append((text, box))
        # Буквы кладутся прямо на крупный рисунок. Раньше они шли отдельным
        # слоем с прозрачным фоном, и на крупной картинке альфа теряла края
        # букв: «Готово» выходило кашей. Слой нужен был, когда текст
        # накладывался уже после уменьшения; теперь рисунок уходит в окно
        # одним куском, и буквы уменьшаются вместе с ним — как на макете.
        d.text((x, y), text, font=face, fill=color, anchor=anchor)

    def _fit(
        self,
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
        text: str,
        max_width: float,
    ) -> str:
        """Укоротить подпись, если она не влезает в своё место.

        Сперва пробуем уложить подпись целиком. Если не выходит — режем по
        словам и ставим многоточие: слово посреди не рвём, и запятые с
        точками к многоточию не прилипают.
        """
        if _text_size(font, text)[0] <= max_width:
            return text
        ellipsis = "…"
        words = text.split()
        while words:
            candidate = " ".join(words).rstrip(".,;:·—- ") + ellipsis
            if _text_size(font, candidate)[0] <= max_width:
                return candidate
            words.pop()
        # Даже одно слово не влезло: тогда режем по буквам.
        short = text
        while short and _text_size(font, short.rstrip(".,;:·—- ") + ellipsis)[0] > max_width:
            short = short[:-1]
        short = short.rstrip(".,;:·—- ")
        return short + ellipsis if short else ""

    # --- перерисовка с задержкой ------------------------------------------

    def _request_render(self, delay: int = 0) -> None:
        if self._render_job is not None or not self._alive:
            return
        self._render_job = delay
        self._after(delay, self._flush_render)

    def _flush_render(self) -> None:
        self._render_job = None
        self._render()

    # --- состояние точки записи -------------------------------------------

    def _start_pulse(self) -> None:
        """Пойти миганию кружка записи.

        Мигание идёт своим чередом и от данных не зависит: кадр за кадром по
        таймеру, раз в _PULSE_MS. Так было и до разделения панели на записи
        и распознавание; теперь и на распознавании кружок мигает, потому что
        мигание не привязано к записи.

        Счётчик кадров растёт сам: по нему видно, что таймер идёт, даже когда
        на панель не приходит ни одной вести.
        """
        if self._pulse_job is None and self._alive:
            self._pulse_started = time.monotonic()
            self._pulse_frames = 0
            self._pulse_job = self._after(_PULSE_MS, self._tick_pulse) or ""

    def _tick_pulse(self) -> None:
        if not self._alive:
            self._pulse_job = None
            return
        if not self._window_shown:
            # Панель спрятана: мигать нечему. Таймер встаёт и заводится снова
            # при показе, а не молотит вхолостую.
            self._pulse_job = None
            return
        self._pulse_frames += 1
        # Следующий кадр ставится даже тогда, когда этот не нарисовался: иначе
        # одна неудача рисунка гасит мигание до конца запуска, и панель
        # застывает на последнем кадре. Ошибка при этом не глотается: её
        # по-прежнему показывает Tk.
        try:
            self._render()
        finally:
            # Следующий кадр — ровно один на круг тика. Раньше он ставился
            # дважды: и до рисования, и после, — и очередь Tk за секунду
            # набегала сотнями задач, а панель тикала ими, пока их не
            # разгрузишь.
            self._pulse_job = self._after(_PULSE_MS, self._tick_pulse) or ""

    def _stop_pulse(self) -> None:
        """Погасить мигание и снять с очереди Tk его следующий кадр.

        Погасить поле мало: уже поставленный `after` доживёт до своего срока,
        снова заведёт сам себя и размножится. Поэтому следующий кадр снимается
        с очереди прямо здесь.
        """
        self._cancel(self._pulse_job)
        self._pulse_job = None

    # --- часы записи --------------------------------------------------------

    def _record_caption(self) -> str:
        """Что написано под кнопками при записи: «Запись 12 сек»."""
        since = self._recording_since
        elapsed = 0.0 if since is None else max(0.0, time.monotonic() - since)
        return _record_note(elapsed)

    def _start_record_clock(self) -> None:
        """Завести часы при записи: подпись меняется каждый круг тика."""
        if self._record_job is not None or not self._alive:
            return
        self._record_job = self._after(_REC_TICK_MS, self._tick_record) or ""

    def _tick_record(self) -> None:
        """Круг часов: если подпись сменилась, перерисовать панель.

        Рисовать каждый круг ни к чему: панель и так идёт кадр за кадром от
        мигания. Здесь только видно, что секунды набежали, и тогда новый текст.
        """
        self._record_job = None
        if not self._alive or self._state != "recording" or not self._window_shown:
            return
        caption = self._record_caption()
        try:
            if caption != self._shown_record_caption:
                self._render()
        finally:
            # Часы идут дальше и тогда, когда кадр не нарисовался: иначе
            # секунды замирают до конца записи. Ошибка рисунка не глотается —
            # её показывает Tk.
            self._record_job = self._after(_REC_TICK_MS, self._tick_record) or ""

    def _stop_record_clock(self) -> None:
        self._cancel(self._record_job)
        self._record_job = None

    def _tween_switch(self, state: _SwitchState, target: float) -> None:
        if not self._alive:
            state.progress = target
            return
        start = state.progress
        step = state.progress

        def _tick(i: int) -> None:
            nonlocal step
            step = start + (target - start) * (i / _COLOR_STEPS)
            state.progress = step
            self._request_render()

        # Шаги плавного переключения идут друг за другом: второй ставится,
        # когда прошёл первый. Раньше все они ставились разом, и очередь Tk
        # держала десять задач на каждое нажатие.
        def _next(i: int) -> None:
            _tick(i)
            if i < _COLOR_STEPS and self._alive:
                self._after(_COLOR_MS, lambda: _next(i + 1))

        self._after(_COLOR_MS, lambda: _next(1))

    # --- мышь ---------------------------------------------------------------

    def _hit(self, x: int, y: int) -> str | None:
        # Координата мыши — экранная, а границы кнопок записаны в точках
        # панели: окно без рамки и со стеклом может быть смещено, и промах
        # на полшага весит кнопкой «Готово». Поэтому проверяем и мышь, и
        # ту же точку внутри окна: попал любым способом — значит, в кнопку.
        candidates = [(int(x), int(y))]
        window = self._window
        if window is not None:
            try:
                candidates.append(
                    (int(window.winfo_rootx()) + int(x), int(window.winfo_rooty()) + int(y))
                )
            except Exception:  # noqa: BLE001 — окно нужно только для промаха
                pass
        for name, box in (
            ("stop", self._hit_stop),
            ("abort", self._hit_abort),
            ("auto", self._hit_auto),
            ("ai", self._hit_ai),
        ):
            if box is None:
                continue
            for cx, cy in candidates:
                if box[0] <= cx < box[2] and box[1] <= cy < box[3]:
                    return name
        return None

    def _on_mouse_down(self, event: tk.Event) -> None:
        widget = getattr(event, "widget", None)
        if widget is not None and widget is not self._label:
            return
        x, y = int(event.x), int(event.y)
        hit = self._hit(x, y)
        if hit is None:
            self._on_drag_press(event)
            return
        # Новое нажатие снимает прежнюю готовность открыть окно промпта.
        self._long_ready = False
        now = time.monotonic()
        if hit == "stop":
            self._pressed_stop_until = now + 0.14
            self._request_render()
            self._on_stop_click()
        elif hit == "abort":
            self._pressed_abort_until = now + 0.14
            self._request_render()
            self._on_abort_click()
        elif hit == "auto":
            self._on_toggle_auto_enter()
        elif hit == "ai":
            # Нажали на ползунок ИИ, но ещё не отпустили. Что это было —
            # решает отпускание: короткое нажатие переключает обработку,
            # долгое открывает окно промпта. Так простое нажатие остаётся
            # простым, а долгое не меняет режим заодно.
            self._press = {
                "at": now,
                "deadline": now + _LONG_PRESS_S,
                "at_pointer": True,
            }
            self._after(int(_LONG_PRESS_S * 1000), self._on_long_hold)

    def _on_long_hold(self) -> None:
        """Палец задержался на ползунке ИИ — обещаем окно промпта.

        Пока ползунок мигает от нажатия, человек видит: держишь — будет окно.
        Окно откроется на отпускании, а если отпускание потерялось — на
        следующем нажатии или на Esc.
        """
        pending = self._press
        if pending is None or self._on_edit_prompt is None:
            return
        if time.monotonic() < float(pending["deadline"]):
            return
        self._long_ready = True
        self._after(0, self._request_render)

    def _on_release(self, event: tk.Event) -> None:
        """Отпускание кнопки мыши: конец перетаскивания и короткое нажатие."""
        self._on_drag_release(event)
        pending = self._press
        if pending is None:
            return
        if not _button_released(event):
            return
        # Отпустили на ползунке или слева от него: промах вправо, в крестик
        # и кнопки, коротким нажатием не считается.
        try:
            x = int(getattr(event, "x", 0))
        except (TypeError, ValueError):
            x = 0
        still_on_slider = (
            self._hit_ai is not None and x <= self._hit_ai[2]
        ) or x < _PANEL_PAD_X
        self._press = None
        if self._long_ready:
            # Держали долго: открываем окно и обработку не трогаем.
            self._long_ready = False
            self._after(0, self._request_render)
            self._open_prompt()
            return
        if not still_on_slider:
            return
        # Короткое нажатие: переключить ИИ, как и раньше.
        self._on_toggle_ai()

    def _on_escape(self, _event: tk.Event) -> None:
        """Esc: открыть окно промпта, когда отпускание мыши потерялось.

        Только когда панель на экране: во время записи, распознавания или
        обработки. Панель спрятана — клавиша не делает ничего: человек её
        не видит, и окно промпта из ниоткуда было бы сюрпризом.
        """
        self._press = None
        self._long_ready = False
        if not self._window_shown:
            return
        self._open_prompt()

    def _open_prompt(self) -> None:
        if self._on_edit_prompt is None:
            return
        try:
            self._on_edit_prompt()
        except Exception as error:  # noqa: BLE001 — окно не должно ронять панель
            _ui_line(f"окно промпта не открылось: {type(error).__name__}: {error}")

    def _on_mouse_up(self, event: tk.Event) -> None:
        self._on_release(event)

    def _on_motion(self, event: tk.Event) -> None:
        if getattr(event, "widget", None) is not self._label:
            return
        self._set_hover(self._hit(int(event.x), int(event.y)))

    def _set_hover(self, hit: str | None) -> None:
        changed = False
        for name, attr in (("stop", "_hover_stop"), ("abort", "_hover_abort"),
                           ("auto", "_hover_auto"), ("ai", "_hover_ai")):
            want = hit == name
            if getattr(self, attr) != want:
                setattr(self, attr, want)
                changed = True
        self._auto_enter_btn.hover = self._hover_auto
        self._ai_btn.hover = self._hover_ai
        if changed:
            self._request_render(_RENDER_DELAY_MS)

    # --- перетаскивание -----------------------------------------------------

    def _reposition(self) -> None:
        """Поставить панель у правого нижнего угла рабочего поля экрана.

        Правый нижний угол берётся у рабочего поля, а не у всего экрана: за
        панелью задач место панели не будет, и нижний край с ползунком не
        уедет под неё. Экран — тот, что ближе к правому нижнему углу или
        под панелью сейчас; у нескольких экранов это тот, на котором она
        стоит.
        """
        if self._root is None or self._window is None:
            return
        if self._drag_active:
            return
        self._window.update_idletasks()
        width, height = self._size
        work = self._work_area()
        right = work[2] if work is not None else _screen_width(self._root)
        bottom = work[3] if work is not None else _screen_height(self._root)
        left = work[0] if work is not None else 0
        top = work[1] if work is not None else 0
        margin_x = self._spec(_MARGIN_X)
        margin_y = self._spec(_MARGIN_Y)
        # Не крупнее рабочего поля: на малом экране лишнее отрежется краем.
        width = min(width, max(1, right - left))
        height = min(height, max(1, bottom - top))
        x = max(left, right - width - margin_x)
        y = max(top, bottom - height - margin_y)
        self._window.geometry(f"{width}x{height}+{x}+{y}")
        self._shown_box = (x, y, width, height)

    def _work_area(self) -> tuple[int, int, int, int] | None:
        """Рабочее поле экрана под панелью: без панели задач.

        Спрашивается у Windows для того экрана, где панель стоит: у
        нескольких экранов и разного масштаба весь экран и рабочее поле
        расходятся, а панель задач бывает только на одном из них.
        """
        if sys.platform != "win32":
            return None
        try:
            from ctypes import wintypes  # noqa: PLC0415

            user32 = ctypes.windll.user32
            x, y = 0, 0
            try:
                x, y = self._window.winfo_x(), self._window.winfo_y()
            except tk.TclError:
                pass
            point = wintypes.POINT(int(x) + 12, int(y) + 12)
            monitor = user32.MonitorFromPoint(point, 2)  # 2 — ближайший

            class _MonitorInfo(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD),
                ]

            info = _MonitorInfo()
            info.cbSize = ctypes.sizeof(_MonitorInfo)
            if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                return None
            rect = info.rcWork
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        except Exception:  # noqa: BLE001 — без системы работаем по всему экрану
            return None

    def _begin_local_grab(self) -> None:
        """Локальный захват: панель остаётся перетаскиваемой, другие окна не блокируются.

        grab_set() здесь не годится — он захватывает мышь глобально и при
        потере кнопки может упереться в проверку Tk «grab failed: window
        not viewable».
        """
        if self._window is None:
            return
        try:
            self._window.tk.call("grab", "current", self._window._w)
        except tk.TclError:
            pass

    def _end_local_grab(self) -> None:
        if self._window is None:
            return
        try:
            self._window.tk.call("grab", "release", self._window._w)
        except tk.TclError:
            pass

    def _on_drag_press(self, event: tk.Event) -> None:
        if self._window is None:
            return
        self._window.update_idletasks()
        self._drag_active = True
        self._drag_moved = False
        self._drag_press = (int(event.x_root), int(event.y_root))
        self._drag_offset = (
            self._window.winfo_x() - int(event.x_root),
            self._window.winfo_y() - int(event.y_root),
        )
        self._begin_local_grab()

    def _on_drag_move(self, event: tk.Event) -> None:
        if not self._drag_active or self._window is None or self._drag_press is None:
            return
        x_root = int(event.x_root)
        y_root = int(event.y_root)
        if not self._drag_moved:
            dx = abs(x_root - self._drag_press[0])
            dy = abs(y_root - self._drag_press[1])
            if max(dx, dy) < _DRAG_THRESHOLD:
                return
            self._drag_moved = True
        self._window.geometry(f"+{x_root + self._drag_offset[0]}+{y_root + self._drag_offset[1]}")

    def _on_drag_release(self, _event: tk.Event) -> None:
        if not self._drag_active or self._window is None:
            return
        self._drag_active = False
        self._drag_press = None
        self._end_local_grab()
        if self._drag_moved:
            self._clamp_to_screen()
        self._drag_moved = False

    def _clamp_to_screen(self) -> None:
        """Не даём утащить панель за пределы рабочего поля экрана.

        За край можно: панель без рамки и без полосы заголовка, и человеку
        порой так удобнее. А вот низ и правый край держатся рабочего поля:
        под панелью задач окно не было бы видно целиком.
        """
        if self._root is None or self._window is None:
            return
        self._window.update_idletasks()
        width, height = self._size
        work = self._work_area()
        if work is None:
            screen_w, screen_h = _screen_width(self._root), _screen_height(self._root)
            work = (0, 0, screen_w, screen_h)
        left, top, right, bottom = work
        x = min(max(self._window.winfo_x(), left - width + _DRAG_BORDER),
                max(left, right - width - _DRAG_BORDER))
        y = min(max(self._window.winfo_y(), top),
                max(top, bottom - height - _DRAG_BORDER))
        self._window.geometry(f"+{x}+{y}")
        self._shown_box = (x, y, width, height)

    # --- вид и тема ---------------------------------------------------------

    def _after(self, delay: int, callback: Callable[[], None]) -> str | None:
        """Поставить действие в очередь потока Tk. None — окно уже закрыто.

        После выхода из цикла окна `after` бросает RuntimeError и пишет его в
        журнал. Это не поломка, поэтому проверяем заранее и молчим.

        Возвращает номер постановки: по нему несостоявшуюся задачу можно
        снять с очереди. Без этого погашенный таймер снова себя заводит, когда
        дойдёт его срок, и очередь Tk пухнет от мертвых задач.
        """
        if self._root is None or not self._alive:
            return None
        try:
            return str(self._root.after(delay, callback))
        except (RuntimeError, tk.TclError):
            return None

    def _cancel(self, job: str | None) -> None:
        """Снять отложенную задачу с очереди Tk, если её срок ещё не пришёл."""
        if not job or self._root is None:
            return
        try:
            self._root.after_cancel(job)
        except (RuntimeError, tk.TclError):
            pass

    def set_style(self, style: str) -> None:
        """Сменить вид панели. Можно звать из любого потока."""
        target = panel_style.normalize_style(style)
        self._after(0, lambda: self._style_changed(target))

    def set_theme(self, theme: str) -> None:
        """Сменить тему: auto (как в Windows), dark, light. Из любого потока."""
        target = panel_style.normalize_theme(theme)
        self._after(0, lambda: self._theme_changed(target))

    def _style_changed(self, style: str) -> None:
        if style == self._style:
            return
        self._style = style
        self._recompute_palette()
        self._request_render()

    def _theme_changed(self, theme: str) -> None:
        self._theme_choice = theme
        self._system_theme = panel_style.system_theme()
        self._recompute_palette()
        self._request_render()

    def _watch_system_theme(self) -> None:
        """Тема Windows может смениться в любой момент: «Как в Windows» идёт следом."""
        if self._root is None or not self._alive:
            return
        current = panel_style.system_theme()
        if current != self._system_theme:
            self._system_theme = current
            if self._theme_choice == "auto":
                self._recompute_palette()
                self._request_render()
        self._after(1500, self._watch_system_theme)

    # --- ползунки и кнопки --------------------------------------------------

    def _on_toggle_auto_enter(self) -> None:
        if self._skip_auto_enter.is_set():
            self._skip_auto_enter.clear()
        else:
            self._skip_auto_enter.set()
        self._tween_switch(self._auto_enter_btn, 0.0 if self._skip_auto_enter.is_set() else 1.0)

    def _on_stop_click(self) -> None:
        if self._on_stop_recording is not None:
            self._on_stop_recording()

    # --- обработка через ИИ ------------------------------------------------

    def _ai_text(self) -> str:
        """Надпись на ползунке: сначала состояние, потом настроенность.

        Отдельной строчки нет намеренно: панель висит у края экрана и растёт
        от любой новой строки. Надпись на ползунке говорит всё, а причина
        читается в подсказке — короткой строке статуса.
        """
        if not self._ai_ready:
            return "ИИ не настроен"
        if self._ai_last_error:
            return "ИИ · ошибка" if self.ai_state() else "ИИ выкл · ошибка"
        # «вкл» не пишется: включённый ползунок это и так говорит, а место в
        # строке кончается — длинная надпись обрезалась бы по живому.
        return "ИИ выкл" if not self.ai_state() else "Обработка ИИ"

    def _ai_hint(self) -> str:
        if not self._ai_ready:
            return "нет ключа: заведите в кабинете федота.рф и вставьте в config.local.json"
        if self._ai_last_error:
            return f"последний запрос не прошёл: {self._ai_last_error}"
        return ""

    def _render_ai(self) -> None:
        self._ai_btn.text = self._ai_text()
        self._ai_btn.progress = 1.0 if self.ai_state() else 0.0
        self._request_render()

    def _on_toggle_ai(self) -> None:
        """Ползунок переключает обработку и запоминает решение.

        Нажатие уходит наружу (`_notify_toggle_ai`), а там оно пишется в
        `config.json`. Так состояние ползунка переживает перезапуск, и в меню
        трея ничего переключать не нужно.

        Состояние берётся из `ai_state()`, а не из второго флага: флагов два, и
        расхождение между ними и превращало каждое второе нажатие в холостое.
        """
        enabled = not self.ai_state()
        self._ai_enabled = enabled
        self._ai_default_enabled = enabled
        self._ai_btn.text = self._ai_text()
        self._tween_switch(self._ai_btn, 1.0 if enabled else 0.0)
        if self._notify_toggle_ai is not None:
            self._notify_toggle_ai(enabled)

    def _apply_reset_session_ai(self) -> None:
        self._ai_enabled = self._ai_default_enabled
        self._ai_btn.text = self._ai_text()
        self._ai_btn.progress = 1.0 if self.ai_state() else 0.0
        self._request_render()

    def ai_state(self) -> bool:
        """Включена ли обработка сейчас. Это и есть состояние ползунка."""
        return self._ai_enabled

    def ai_enabled(self) -> bool:
        return self.ai_state()

    def set_ai_default(self, enabled: bool) -> None:
        """Применить решение, сохранённое в настройках, и показать его на ползунке."""
        self._ai_default_enabled = enabled
        self._ai_enabled = enabled
        if self._alive and self._root is not None:
            self._after(0, self._apply_reset_session_ai)

    def set_ai_ready(self, ready: bool) -> None:
        """Сказать панели, настроена ли обработка. Без ключа ползунок об этом пишет."""
        self._ai_ready = ready
        if self._alive and self._root is not None:
            self._after(0, self._render_ai)

    def ai_ready(self) -> bool:
        return self._ai_ready

    def ai_hint(self) -> str:
        return self._ai_hint()

    def set_ai_error(self, reason: str | None) -> None:
        """Показать на ползунке, что последний запрос к модели не прошёл."""
        self._ai_last_error = reason
        if self._alive and self._root is not None:
            self._after(0, self._render_ai)

    def _on_abort_click(self) -> None:
        self._skip_auto_enter.set()
        self._tween_switch(self._auto_enter_btn, 0.0)
        if self._on_abort is not None:
            self._on_abort()
        # Панель закроется после фактической остановки транскрибации в main.py

    def _apply_reset_session(self) -> None:
        self._skip_auto_enter.clear()
        self._auto_enter_btn.progress = 1.0
        self._clear_stages()
        self._apply_reset_session_ai()
        self._state = "recording"
        # Начало записи ставится здесь же: за ним видно «Запись N сек». Без
        # этого живой путь оставался без часов: main.py сперва зовёт
        # `reset_session()` (а он сразу переводит панель в запись), и только
        # потом `set_activity("recording")` — а тот видит, что состояние уже
        # «запись», и начало записи не ставит. Секунды стояли на нуле.
        self._recording_since = time.monotonic()
        self._render()

    def _clear_stages(self) -> None:
        """Ступени с нуля, без оглядки на прежнее состояние.

        Зовётся при каждом нажатии, до всякой вести о ходе работы. Иначе
        панель успевала нарисоваться от прошлой диктовки — с полосой под
        конец — и только потом ползла назад к нулю.
        """
        self._transcribe_done = False
        self._ai_result = None
        self._progress = 0.0
        self._shown = 0.0
        self._ai_progress = 0.0
        self._ai_shown = 0.0
        self._ai_note = ""
        self._ai_elapsed = 0.0
        self._ai_started = time.monotonic()

    def reset_session(self) -> None:
        if self._alive and self._root is not None:
            self._after(0, self._apply_reset_session)

    def skip_auto_enter(self) -> bool:
        return self._skip_auto_enter.is_set()

    # --- состояния ----------------------------------------------------------

    # --- ход работы: две ступени и плавная заливка --------------------------

    def _reset_stages(self, state: ActivityState) -> None:
        """Смена состояния: что описывает старый ход, то стираем.

        Доли сбрасывать обязательно: иначе вторая диктовка начиналась бы с
        заполненной до половины полосы от прошлой. Смена «распознаю» ↔
        «обрабатываю» — это переход между ступенями, а не новая диктовка:
        доли тут остаются, их ведёт метка ступени.
        """
        self._transcribe_done = False
        self._ai_result = None
        self._ai_progress = 0.0
        self._ai_note = ""
        self._ai_elapsed = 0.0
        # Смена «распознаю» ↔ «обрабатываю» — переход между ступенями.
        if state in ("transcribing", "processing"):
            return
        self._progress = 0.0
        self._shown = 0.0
        self._ai_shown = 0.0

    def _note_ai_progress(self) -> None:
        """Заметить, что пришли вести от обработки ИИ.

        Счётчик распознавания зовёт панель с долей распознавания раз в
        полсекунды и без всяких вестей об ИИ. Вести про ИИ приходят без доли.
        Поэтому весть без доли — это про ИИ.
        """
        if self._state != "processing":
            return
        self._transcribe_done = True
        self._ai_elapsed += max(0.0, time.monotonic() - self._ai_started)
        self._ai_started = time.monotonic()
        self._ai_progress = min(0.94, self._ai_progress + 0.1)
        self._ai_note = self._detail or self._ai_note

    def _move_progress(self, progress: float | None) -> None:
        """Раздать пришедшую долю нужной ступени."""
        if progress is None:
            return
        value = max(0.0, min(1.0, progress))
        if self._state == "processing":
            self._ai_progress = max(self._ai_progress, min(0.94, value))
        else:
            self._transcribe_done = False
            # Задним числом доля не уходит: иначе заполненная полоса
            # откатывалась бы назад, когда неточная оценка сдаёт позиции.
            if value >= 0.999:
                self._transcribe_done = True
            self._progress = value if value >= self._progress else self._progress

    def _start_bar(self) -> None:
        if self._bar_job is not None or not self._alive:
            return
        self._bar_job = self._after(_BAR_MS, self._tick_bar) or ""

    def _stop_bar(self) -> None:
        """Погасить ход и снять с очереди Tk его следующий кадр.

        Так же, как у мигания: иначе поставленный `after` доживёт до срока и
        снова заведёт сам себя, и очередь Tk наполнится кадрами хода, которого
        уже нет.
        """
        self._cancel(self._bar_job)
        self._bar_job = None

    def _tick_bar(self) -> None:
        """Кадр хода: подтянуть доли и, если надо, перерисовать.

        Отсвет и мягкое приближение доли — тоже движение, поэтому панель
        обновляется и когда новых вестей нет.
        """
        if not self._alive or self._state in ("idle", "recording"):
            self._bar_job = None
            return
        busy = self._state == "processing"
        near = self._step(self._shown, self._progress)
        if busy:
            near = max(near, self._step(self._ai_shown, self._ai_progress))
        self._shown = near
        if busy:
            self._ai_shown = near
        try:
            self._render()
        finally:
            # Ход идёт дальше и тогда, когда кадр не нарисовался: иначе полоса
            # замирает до следующей вести о доле, а она приходит раз в
            # полсекунды и только на распознавании.
            self._bar_job = self._after(_BAR_MS, self._tick_bar) or ""

    @staticmethod
    def _step(shown: float, target: float) -> float:
        """Один шаг к цели: к концу подходит медленнее, как поезд к станции."""
        delta = target - shown
        if abs(delta) < 0.004:
            return target
        return shown + delta * 0.22

    def mark_transcribed(self) -> None:
        """Распознавание позади: первая ступень заполнена, начинается вторая.

        Состояние здесь не меняется: его ставит вызывающий код следующей
        вестью. Иначе три разных действия наперегонки переставляли бы
        состояние друг за другом, а рисуется по последнему.
        """
        if self._window is None:
            return

        def _apply() -> None:
            self._mark_now()
            self._render()

        self._after(0, _apply)

    def _mark_now(self) -> None:
        """То же без очереди: метку порой надо поставить в середине отрисовки."""
        self._transcribe_done = True
        self._progress = 1.0
        self._shown = 1.0
        self._ai_result = None
        self._ai_progress = 0.0
        self._ai_shown = 0.0
        self._ai_note = ""
        self._ai_elapsed = 0.0
        self._ai_started = time.monotonic()

    def set_live_text(self, text: str, active: bool = True) -> None:
        """Текста на панели нет: панель — только управление.

        Оставлено пустым нарочно: диктовка пишется в окно, где стоит курсор,
        а на панели, висящей поверх экрана, текст только мешал и обрезался.
        """
        return

    def set_ai_finished(self, recovered: bool = True) -> None:
        """Обработка закончилась. С `recovered` — вторая ступень вышла.

        Когда не вышло, метка ступени перечёркивается: человек видит, что
        текст ушёл в вставку без обработки, а не что панель просто исчезла.
        """
        if self._window is None:
            return

        def _apply() -> None:
            # Не «идёт обработка» — значит после неё панель уже погасили или
            # перевели в простой. Тогда итог второй ступени никому не нужен.
            if self._state == "idle":
                return
            self._ai_progress = 1.0
            self._ai_shown = 1.0
            self._ai_result = True if recovered else False
            self._render()

        self._after(0, _apply)

    def _apply_update(
        self,
        state: ActivityState,
        detail: str = "",
        progress: float | None = None,
    ) -> None:
        if self._window is None:
            return
        previous = self._state
        self._state = state
        self._detail = detail.strip()
        if state != previous:
            self._reset_stages(state)
        self._note_ai_progress()
        self._move_progress(progress)
        # Состояние и доли переживают переезд окна: рисунок после переезда
        # берёт их отсюда, а не из прошлой раскладки. Иначе окно пришло бы на
        # место с высотой одного состояния, а рисунок вышел бы другого.
        start = state
        if state == "recording":
            # Часы записи: «Запись N сек» идут от этого мгновения. Если
            # состояние уже было «запись» (его поставил `reset_session`), а
            # начала записи нет, оно ставится здесь, а не живёт пустым.
            if previous != "recording" or self._recording_since is None:
                self._recording_since = time.monotonic()
        else:
            self._recording_since = None

        if state == "idle":
            self._stop_pulse()
            self._stop_bar()
            self._stop_record_clock()
            self._hide_window()
            return

        if not self._window_shown:
            # Сперва показать окно, потом завести мигание: спрятанная панель
            # мигание не ведёт, и таймер, заведённый раньше показа, тут же
            # встал бы сам.
            self._render()
            self._present()
            # Доли прошлого хода на экране не нужны: полоса начинается с
            # чистой. Здесь второй рисунок, а не в начале: окно пришло на
            # место со своей высотой, и рисунок того же размера его не зовёт.
            self._reset_stages(start)
            self._render()
        else:
            # Окно уже на экране — его не перепоказываем: показанное раз окно
            # не мелькает на каждом шаге хода. Рисунок дошлём без
            # перестановки, иначе сброс долей ждал бы конца хода.
            self._render()
            self._keep_in_work_area()
            self._window.update_idletasks()
            self._window.update()

        # Мигание идёт по таймеру в любом состоянии, когда панель видна, — и
        # на записи, и на распознавании, и на обработке. Раньше мигание шло
        # только на записи, а на распознавании выхватывалось редкими кадрами
        # от прихода данных: красный кружок выглядел застывшим.
        if self._pulse_job is None:
            self._start_pulse()
        self._start_bar()
        # Часы записи: подпись «Запись 12 сек» идёт сама, и заводить их надо
        # только на записи. Иначе на распознавании на каждую весть о доле
        # ставилась бы задача, которая тут же встаёт.
        if state == "recording":
            self._start_record_clock()
        else:
            self._stop_record_clock()

    def _keep_in_work_area(self) -> None:
        """Держать нижний край панели над панелью задач, не трогая её верх.

        Высота у записи и работы разная, но низ окна при росте остаётся на
        месте (см. `_layout` и `_grow_window_up`). А если человек сам
        перетащил панель за низ рабочего поля или экран повернулся, то при
        смене состояния панель поправляется только вверх: от нижнего края
        рабочего поля, а не вниз.
        """
        if self._window is None or self._root is None:
            return
        work = self._work_area()
        if work is None:
            return
        width, height = self._size
        try:
            x, y = self._window.winfo_x(), self._window.winfo_y()
        except tk.TclError:
            return
        bottom = work[3]
        top = work[1]
        wanted = max(top, bottom - height - self._spec(_DRAG_BORDER))
        if y > wanted:
            self._window.geometry(f"+{x}+{wanted}")
            self._shown_box = (x, wanted, width, height)
        elif self._shown_box is None:
            self._shown_box = (x, y, width, height)

    def _present(self) -> None:
        """Вывести окно на экран готовым: размер, место, без рамки, с рисунком.

        Показанное окно Tk одевает в рамку Windows, и дерево виджетов уходит
        в Windows таким, каким было до показа: на экране мелькает голое окно
        с рамкой и пустым нутром. Поэтому сперва размер, потом просьба о
        показе, потом досылка виджетов и рисунка, и только потом окно выходит
        на экран.

        Рисунок к моменту показа уже нарисован: панель рисует картинку в
        `_render`, а не в этом методе. Иначе на экране на миг висела бы
        картинка прошлой диктовки — с полосой под конец.
        """
        if self._window is None:
            return
        width, height = self._size
        try:
            self._window.withdraw()
            self._window.geometry(f"{width}x{height}")
            self._window.update_idletasks()
            self._window.overrideredirect(False)
            self._window.geometry(f"{width}x{height}")
            self._window.update_idletasks()
            self._window.overrideredirect(True)
        except tk.TclError:
            pass
        # Сначала размер, потом край рабочего поля: иначе край считался бы по
        # старой высоте, а панель встала бы не на место.
        self._window.update_idletasks()
        self._glass.reapply()
        self._reposition()
        # Рисунок — до показа: тогда окно выходит сразу с панелью нужного
        # состояния, а не с той, что осталась от прошлого раза.
        self._render()
        self._glass.mark_service_window()
        self._window.deiconify()
        self._window.lift()
        # Досылка всего, что накопилось у Tk: рисунок в метке выполняется по
        # событию «простоя», а не сразу. Без досылки окно выходит на экран
        # раньше рисунка и держит пустое нутро весь показ.
        try:
            for _ in range(8):
                self._window.update_idletasks()
                self._window.update()
                time.sleep(0.02)
        except tk.TclError:
            pass
        # Служебный признак и вид окна Windows пересчитывает с задержкой: без
        # этой паузы и второго пересчёта на месте панели остаётся пустая
        # плашка.
        try:
            self._window.tk.call("update", "idletasks")
            self._window.tk.call("update")
        except (tk.TclError, RuntimeError):
            pass
        self._window_shown = True

    def _hide_window(self) -> None:
        """Убрать панель с экрана. Окно не пересобирается: оно одно на запуск."""
        if self._window is None:
            return
        self._window.withdraw()
        self._window_shown = False

    def flush(self) -> None:
        """Вывести на экран всё, что уже нарисовано, не дожидаясь событий Tk.

        Сброс панели и её картинка ставятся в очередь Tk по одному вызову на
        весть. `update_idletasks` доводит до конца только то, что на `idle`:
        картинку в метке он выводит, но панель из-за перерисовок не
        освобождается, а `idle` для смены собственной картинки панели Tk
        держит занятым. Поэтому здесь `update`: он делает и это, и `idle`.
        """
        if self._window is None:
            return
        try:
            self._window.update()
        except tk.TclError:
            pass

    def update(
        self,
        state: ActivityState,
        detail: str = "",
        progress: float | None = None,
    ) -> None:
        self._after(0, lambda: self._apply_update(state, detail, progress))

    def set_level(self, level: float) -> None:
        """Громкость микрофона 0..1: панель показывает, что её слышно.

        Метода не было до переноса: громкость пришла вместе с ним, и
        `tray.py` зовёт его при каждой записи. На этой панели столбика
        громкости нет, поэтому число принимается и никуда не идёт — но
        падение приложения из-за чужого вызова недопустимо.
        """
        return

    def page_state(self) -> dict[str, Any]:
        """Что панель показывает прямо сейчас, одним ответом.

        У страницы это было состояние для неё. Здесь тот же словарь по тем
        же ключам — по нему видно, что у панели на уме, не заглядывая в
        рисунок. Длительность считается по метке начала записи.
        """
        state = self._state
        elapsed = 0.0
        if self._recording_since is not None:
            elapsed = max(0.0, time.monotonic() - self._recording_since)
        note = ""
        if self._ai_result is not None:
            note = "готово" if self._ai_result else "без обработки"
        elif self._ai_enabled and self._transcribe_done:
            note = _seconds_note(self._ai_elapsed)
        return {
            "mode": "work" if state in ("transcribing", "processing") else "recording",
            "activity": state,
            "detail": self._detail,
            "duration": round(elapsed, 2),
            "level": 0.0,
            "auto_enter": not self._skip_auto_enter.is_set(),
            "ai_enabled": self.ai_state(),
            "ai_ready": self._ai_ready,
            "ai_error": self._ai_last_error,
            "ai_hint": self._ai_hint(),
            "transcribe_progress": round(self._shown, 3),
            "transcribe_done": self._transcribe_done,
            "ai_progress": round(self._ai_shown, 3),
            "ai_note": note,
            "ai_result": self._ai_result,
            "style": self._style,
            "theme": panel_style.resolve_theme(self._theme_choice, self._system_theme),
        }

    def stop(self) -> None:
        if self._root is None:
            return

        def _shutdown() -> None:
            # Здесь только гаснут таймеры и делается выход из цикла окон.
            # Окно и главное окно Tk закрывает тот поток, который их завёл, —
            # уже после того, как цикл окон отпустил очередь, см.
            # `_run_guarded`.
            self._alive = False
            self._stop_pulse()
            self._stop_bar()
            self._stop_record_clock()
            self._cancel(self._render_job)
            self._render_job = None
            root = self._root
            try:
                root.quit()
            except (tk.TclError, RuntimeError):
                pass

        self._after(0, _shutdown)

    def _clear_tk(self, *talking: Any) -> None:
        """Убрать разговор с Tk в потоке, который его завёл.

        Tcl считает разговор с Tk живым, пока на него есть хоть одна ссылка у
        питона, и убирает свой таймер сам при удалении последней. В каком
        потоке это случится — важно: если удаление попадёт не в тот поток, что
        завёл разговор, Tcl бросает «Tcl_AsyncDelete: async handler deleted by
        the wrong thread» и рушит процесс. Поэтому ссылки убираются здесь, в
        потоке панели.
        """
        for item in talking:
            if item is None:
                continue
            interp = getattr(item, "tk", None)
            try:
                item.tk = None
            except Exception:  # noqa: BLE001
                pass
            if interp is not None:
                try:
                    interp.deletecommand(str(item))
                except Exception:  # noqa: BLE001
                    pass
            del interp
        self._tk_cleared.set()

    def _root_thread_alive(self) -> bool:
        """Дошагал ли поток панели до уборки разговора с Tk."""
        event = self._tk_cleared
        return event is not None and not event.is_set()

    def stop_safely(self, wait: float = 0.5) -> bool:
        """Остановить панель и дождаться, пока разговор с Tk уберётся.

        Возвращает True, если поток панели дошёл до уборки. Нужно тому, кто
        поднимает панель заново в том же процессе (снимки, проверки): иначе
        уничтожение прежнего разговора с Tk падает на его же поток, и весь
        процесс рушится при выходе.
        """
        self.stop()
        limit = time.monotonic() + wait
        while time.monotonic() < limit:
            if not self._root_thread_alive():
                return True
            time.sleep(0.02)
        return not self._root_thread_alive()

    @staticmethod
    def _close_windows(window: tk.Misc | None, root: tk.Misc | None) -> None:
        """Закрыть окно панели и главное окно Tk — в потоке, который их завёл.

        Окно закрывается по-настоящему, а не только забывается: иначе оно
        остаётся на экране и в процессе до конца запуска, и панель, которую
        поднимают заново в том же процессе (снимки, проверки), садится к уже
        занятому окну. Главное окно Tk закрывается следом: без него у процесса
        не остаётся скрытого окна, и следующая панель заводит своё.
        """
        for name in (window, root):
            if name is None:
                continue
            try:
                name.destroy()
            except (tk.TclError, RuntimeError):
                pass


class _PageStatusPanel:
    """Панель-страница в браузерном движке — задел, не рабочая ветка.

    Перенос панели на страницу `ui/panel.html` сломался: страница живёт в
    цикле окон отдельного процесса, панель появлялась сама, кнопки не
    доходили до Python, окно выходило не по макету. Здесь оставлено только
    знание, что страны — задел: сам код страницы не выброшен и лежит в `ui/`
    и в истории git. Рабочая ветка — `_TkStatusPanel`, она и стоит по
    умолчанию.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError(
            "панель-страница не работает: перенос сломан; "
            "панель рисуется встроенной графикой"
        )

