from __future__ import annotations

import threading
from collections.abc import Callable

import numpy as np

from dictation import chunking
from dictation.chunking import format_text, split
from dictation.cleanup import load_fillers, remove_fillers
from dictation.pauses import find_pauses, join_parts, piece_bounds, separators
from dictation.recorder import SAMPLE_RATE
from transcribe import load_model, transcribe_gigaam


# Громкость, при которой модель понимает речь. Громкая запись пиковой
# громкостью до 0.9 (около 90 % шкалы) распознаётся только на части уровней
# громкости: кусок с «раз два три» давался пустым при полной шкале и давал
# слова при 12 %. Поэтому громкая запись успокаивается до этого уровня, а
# если вышло пусто — пробуются и другие уровни.
_CALM_LEVEL = 0.6
_GAIN_ATTEMPTS = (1.0, 0.3, 0.12)


def _gain_audio(audio: np.ndarray, gain: float) -> np.ndarray:
    """Запись той же громкости, но на новой шкале.

    Дробная громкость тянет деликатные звуки речи вверх: у GigaAM на записи
    от 4 ноября это и отличало пустой ответ от слов.
    """
    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    if peak <= 0:
        return audio
    if gain == 1.0:
        if peak <= _CALM_LEVEL:
            return audio
        gain = _CALM_LEVEL / peak
    return np.clip(audio.astype(np.float32) * gain, -1.0, 1.0)


# Ответ на шум: одиночные междометия и служебные словечки. Если модель
# ответила только ими, а другой уровень громкости даёт слова — берутся слова.
_NOISE_WORDS = frozenset(
    {"э", "угу", "ага", "мм", "м", "да", "нет", "три", "раз", "два", "почему", "так", "ну"}
)


def _useful(text: str) -> bool:
    """Есть ли в ответе модели слово, а не только междометие.

    «Три.» и «Э-э» — обычный ответ на шум. Ради такого не стоит жечь время
    на повторное распознавание: текст уже есть, и человеку он нужен.
    """
    words = [word for word in text.replace("ё", "е").split() if any(ch.isalpha() for ch in word)]
    if len(words) >= 2:
        return True
    if not words:
        return False
    word = words[0].strip(".,!?-…").lower()
    return len(word) > 2 and word not in _NOISE_WORDS


def _log_pauses(message: str) -> None:
    """Строка о паузах в журнал приложения (`dictation.log`).

    Пишется через тот же журнал, что и остальное приложение: отдельного
    журнала у модели нет, а без строки не видно, почему текст вышел одной
    строкой там, где человек молчал.
    """
    try:
        from dictation.main import log_line  # noqa: PLC0415

        log_line(message)
    except Exception:  # noqa: BLE001 — журнал не должен ронять распознавание
        try:
            print(message)
        except Exception:  # noqa: BLE001
            pass


class Transcriber:
    def __init__(
        self,
        model: str = "v3_e2e_rnnt",
        cpu_threads: int = 0,
        remove_fillers_enabled: bool = True,
        pause_newline_s: float = 3.5,
        pause_paragraph_s: float = 7.0,
    ) -> None:
        self._model_name = model
        self._remove_fillers = remove_fillers_enabled
        self._fillers = load_fillers() if remove_fillers_enabled else []
        # Пороги пауз: сколько молчания рождает новую строку и новый абзац
        # (см. `pauses`). Ноль у любого — эта ступень не ставится.
        self.pause_newline_s = max(0.0, float(pause_newline_s))
        self.pause_paragraph_s = max(0.0, float(pause_paragraph_s))
        self._lock = threading.Lock()
        self._model, self._device, self._compute_type = load_model(model, cpu_threads)

    def _recognize(self, audio: np.ndarray) -> str:
        """Распознать одну запись; пусто — не сказало ничего.

        Сначала как есть. Если вышло пусто или одно междометие, запись идёт
        на другие уровни громкости: так модель понимает то же самое иначе.
        """
        if not len(audio):
            return ""
        first = ""
        for index, gain in enumerate(_GAIN_ATTEMPTS):
            text = transcribe_gigaam(self._model, _gain_audio(audio, gain))
            text = self._postprocess(text)
            if index == 0:
                first = text
            # Пустота и слова-однодневки («э-э», «угу») не считаются: на них
            # перебор продолжается. Иначе пустой текст от первого прохода
            # уходил бы в журнал как «распознан пустой текст».
            if text and (index == 0 or _useful(text)):
                return text
        return first

    @property
    def device(self) -> str:
        return self._device

    def runtime_label(self) -> str:
        return f"gigaam/{self._model_name}, {self._device}"

    def _postprocess(self, text: str) -> str:
        text = text.strip()
        if self._remove_fillers and text:
            text = remove_fillers(text, self._fillers)
        return text

    def transcribe(
        self,
        audio: np.ndarray,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> str:
        """Распознать запись.

        Длинная запись режется на куски: поданная целиком, она не даёт текста
        вовсе — модель обучена на коротких фразах, и обработка на этом встаёт.
        `on_progress` получает (готово кусков, всего кусков): на длинной
        диктовке это единственный признак, что работа идёт, а не зависла.

        Между кусками ставятся строки и абзацы по паузам в речи: куски
        режутся по времени, а паузы — по человеку, и совпадают они редко.
        """
        with self._lock:
            if not len(audio):
                return ''
            # Текст строчными буквами возвращает сама модель, поэтому
            # предложения собираются внутри куска (см. ormat_text), а
            # между кусками ставятся строки и абзацы по паузам.
            pieces = self._split(audio)
            parts: list[str] = []
            total = len(pieces)
            for index, piece in enumerate(pieces, start=1):
                # Пустой кусок (один звук) модель не читает: он держит
                # паузу на месте, чтобы её увидела разбивка.
                parts.append(format_text(self._recognize(piece)) if len(piece) else '')
                if on_progress is not None:
                    try:
                        on_progress(index, total)
                    except Exception:
                        pass
            seps = self._separators(audio, pieces)
            joined = format_text(join_parts(parts, seps))
            return self._postprocess(joined)

    def _split(self, audio: np.ndarray) -> list[np.ndarray]:
        """Куски записи для модели.

        Нарезка та же, что была: куски до тридцати секунд по самому тихому
        месту. Пауза видна, только если она кончилась внутри куска: паузу
        на стыке кусков не видит ни нарезка, ни модель, и такие паузы
        ложатся в журнал строкой `pauses`. Опыт с нарезкой под паузы
        (куски по двадцать секунд, короткий хвост переезжает в предыдущий
        кусок) описан в README: длинный кусок распознаётся быстрее, но
        текст на нём хуже, поэтому оставлена прежняя нарезка.
        """
        pieces = chunking.split(audio, SAMPLE_RATE)
        if not pieces:
            return []
        if self.pause_newline_s <= 0 and self.pause_paragraph_s <= 0:
            return pieces
        return chunking.merge_pieces(pieces, SAMPLE_RATE)

    def _separators(self, audio: np.ndarray, pieces: list[np.ndarray]) -> list[str]:
        """Чем кончается каждый кусок, кроме последнего: '', '\\n' или '\\n\\n'.

        Пороги выключены — разделителей нет. Иначе на каждый стык кусков
        пускается окно вокруг стыка: пауза может быть только там, а тишину
        по всей записи искать не нужно — стыков немного.
        """
        if self.pause_newline_s <= 0 and self.pause_paragraph_s <= 0:
            return [""] * (len(pieces) - 1)
        bounds = piece_bounds(pieces)
        reach = int((self.pause_paragraph_s + 1.0) * SAMPLE_RATE)
        gaps: list[float] = []
        for (_start_a, end_a), (start_b, _end_b) in zip(bounds, bounds[1:]):
            window_start = max(0, end_a - reach)
            window_end = min(len(audio), start_b + reach)
            local = find_pauses(audio[window_start:window_end], SAMPLE_RATE)
            # Пауза по стыку: она начинается до конца одного куска и
            # кончается после начала другого. Ищу в окне, а не по всей
            # записи: пауза мимо стыка на текст не влияет.
            gaps.append(_overlap_pause(local, window_start, end_a, start_b))
        _log_pauses(
            f"паузы на стыках кусков ({self._model_name}): "
            + (
                ", ".join(
                    f"{end / SAMPLE_RATE:.1f} с — пауза {gap:.1f} с"
                    for (_start, end), gap in zip(bounds, gaps)
                    if gap > 0
                )
                or "ни одной"
            )
        )
        return separators(gaps, self.pause_newline_s, self.pause_paragraph_s)


def _overlap_pause(
    local: list[tuple[float, float, float]],
    window_start: int,
    end_a: int,
    start_b: int,
) -> float:
    """Пауза по стыку двух кусков: начинается до его конца, кончается после.

    Ищется в окне вокруг стыка: находка длиной «ноль» — это стык внутри
    речи, а не пауза.
    """
    best = 0.0
    for begin, finish, length in local:
        begin_count = window_start + begin * SAMPLE_RATE
        finish_count = window_start + finish * SAMPLE_RATE
        if finish_count >= end_a - SAMPLE_RATE * 0.3 and begin_count <= start_b + SAMPLE_RATE * 0.3:
            best = max(best, length)
    return best
