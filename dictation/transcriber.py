from __future__ import annotations

import threading
from collections.abc import Callable

import numpy as np

from dictation import chunking
from dictation.chunking import format_text, split
from dictation.cleanup import load_fillers, remove_fillers
from dictation.onnx_model import get_model as get_onnx_model
from dictation.onnx_model import has_model as has_onnx_model
from dictation.pauses import find_pauses, join_parts, separators
from dictation.recorder import SAMPLE_RATE


def _load_model(model: str, cpu_threads: int):
    """Модель GigaAM из выгруженной папки; нет её — старая через torch."""
    if has_onnx_model(model):
        return get_onnx_model(model, threads=cpu_threads)
    from transcribe import load_model

    return load_model(model, cpu_threads)[0]


# Куски короче этой доли секунды отдельно моделью не читаются: это щелчок или
# шум, а не фраза. Звук при этом не выбрасывается — он приклеивается к
# соседнему куску, чтобы слово не потерялось.
MIN_PIECE_S = 0.5

# Разрезы ближе этого расстояния друг к другу считаются одним: пауза даёт
# один разрез, и предел длины рядом с ней не должен резать второй раз.
MIN_CUT_GAP_S = 0.25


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

    Пишется тем же журналом, что и остальное приложение: отдельного журнала
    у модели нет, а без строки не видно, почему текст вышел одной строкой там,
    где человек молчал. Ошибку журнала не глотаем молча: причина ложится в
    stderr приложения.
    """
    from dictation import config  # noqa: PLC0415
    from dictation.main import log_line  # noqa: PLC0415

    log_line(config.CONFIG_PATH.parent, message)


class Transcriber:
    def __init__(
        self,
        model: str = "v3_e2e_rnnt",
        cpu_threads: int = 0,
        remove_fillers_enabled: bool = True,
        pause_newline_s: float = 2.0,
        pause_paragraph_s: float = 6.0,
    ) -> None:
        self._model_name = model
        self._remove_fillers = remove_fillers_enabled
        self._fillers = load_fillers() if remove_fillers_enabled else []
        # Пороги пауз: сколько молчания рождает новую строку и новый абзац
        # (см. `pauses`). Ноль у любого — эта ступень не ставится.
        self.pause_newline_s = max(0.0, float(pause_newline_s))
        self.pause_paragraph_s = max(0.0, float(pause_paragraph_s))
        self._lock = threading.Lock()
        # Модель из выгруженной папки (`models/onnx`) работает без torch: её
        # поднимает `onnx_model`. torch нужен только для прежней, не выгруженной.
        self._model = _load_model(model, cpu_threads)
        self._device = "cpu"
        self._compute_type = "onnx"

    def _recognize(self, audio: np.ndarray) -> str:
        """Распознать одну запись; пусто — не сказало ничего.

        Сначала как есть. Если вышло пусто или одно междометие, запись идёт
        на другие уровни громкости: так модель понимает то же самое иначе.
        """
        if not len(audio):
            return ""
        first = ""
        for index, gain in enumerate(_GAIN_ATTEMPTS):
            text = self._model.transcribe(_gain_audio(audio, gain))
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
        label = getattr(self._model, "runtime_label", None)
        if callable(label):
            return label()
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

        Режется не только по пределу длины, но и по паузам человека: разрез
        ставится в середину паузы, и на её месте в тексте встаёт новая строка
        или абзац. Так разбивка видна на любой диктовке, а не только на стыке
        30-секундных кусков, как было раньше.
        """
        with self._lock:
            if not len(audio):
                return ''
            # Текст строчными буквами возвращает сама модель, поэтому
            # предложения собираются внутри куска (см. `format_text`), а
            # между кусками ставятся строки и абзацы по паузам.
            pieces, seps = self._split_detail(audio)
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
            joined = format_text(join_parts(parts, seps))
            return self._postprocess(joined)

    def _split(self, audio: np.ndarray) -> list[np.ndarray]:
        """Куски записи для модели, без разделителей.

        Оставлено для прежних зовов (`tests/check_long_transcribe.py`):
        разделители считаются в `_split_detail`, а здесь только звук.
        """
        pieces, _seps = self._split_detail(audio)
        return pieces

    def _split_detail(self, audio: np.ndarray) -> tuple[list[np.ndarray], list[str]]:
        """Куски и разделители между ними: режем по паузам и по пределу длины.

        Разрез помнит, из-за чего он: пауза (и сколько её секунд) или предел
        длины куска. Разделитель ставится только от паузы: 2 с — новая строка,
        6 с — новый абзац; у предела длины — обычный пробел.

        Пороги выключены — разбивки нет, нарезка прежняя.
        """
        pieces = chunking.split(audio, SAMPLE_RATE)
        if not pieces:
            return [], []
        if self.pause_newline_s <= 0 and self.pause_paragraph_s <= 0:
            return pieces, [""] * (len(pieces) - 1)
        cuts = self._cuts(audio, pieces)
        cut_pieces, seps = _cut_at(audio, cuts)
        _log_pauses(
            f"разрывы по паузам ({self._model_name}): "
            + (
                ", ".join(
                    f"{position / SAMPLE_RATE:.1f} с — "
                    + ("предел длины" if not sep else
                       ("новый абзац" if sep == "\n\n" else "новая строка"))
                    for position, sep in cuts
                )
                or "ни одного"
            )
        )
        return _glue_tiny(cut_pieces, seps)

    def _cuts(self, audio: np.ndarray, pieces: list[np.ndarray]) -> list[tuple[int, str]]:
        """Где резать запись и чем кончится каждый разрез.

        Два вида разрезов: предел длины (границы прежней нарезки на куски до
        тридцати секунд, по самому тихому месту) и паузы человека. Пауза
        важнее: если рядом с ней оказался предел длины, разрез остаётся один —
        по паузе, вместе с её разделителем.
        """
        cuts: list[tuple[int, str]] = []
        # Самый слабый из включённых порогов: по нему режем, а какой
        # разделитель поставить — решают оба порога.
        cut_s = min(value for value in (self.pause_newline_s, self.pause_paragraph_s)
                    if value > 0)
        pauses = find_pauses(audio, SAMPLE_RATE, min_pause_s=cut_s)
        # Предел длины, который лёг внутрь паузы, не нужен: пауза уже режет
        # запись посередине, и второй разрез рядом дал бы кусок из тишины.
        # Края паузы считаются её частью с запасом: нарезка ставит разрез в
        # самое тихое место, и он попадает ровно на начало паузы.
        grace = int(0.3 * SAMPLE_RATE)
        offset = 0
        for piece in pieces[:-1]:
            offset += len(piece)
            inside = any(
                int(start * SAMPLE_RATE) - grace < offset
                < int(end * SAMPLE_RATE) + grace
                for start, end, _length in pauses
            )
            if not inside:
                cuts.append((offset, ""))
        for start, end, length in pauses:
            position = int((start + end) / 2 * SAMPLE_RATE)
            cuts.append((position, separators([length], self.pause_newline_s,
                                              self.pause_paragraph_s)[0]))
        cuts.sort()
        # Близкие разрезы сливаются в один: пауза и предел длины рядом — один
        # разрез, и разделитель у него от паузы (он сильнее пробела).
        merged: list[tuple[int, str]] = []
        gap = int(MIN_CUT_GAP_S * SAMPLE_RATE)
        for position, sep in cuts:
            if merged and position - merged[-1][0] < gap:
                if len(sep) > len(merged[-1][1]):
                    merged[-1] = (merged[-1][0], sep)
                continue
            merged.append((position, sep))
        return merged


def _cut_at(audio: np.ndarray, cuts: list[tuple[int, str]]) -> tuple[list[np.ndarray], list[str]]:
    """Разрезать запись по местам разрезов. `seps[i]` — конец куска `i`.

    Межкусок длиной в ноль не заводится: два разреза рядом дают один кусок,
    а не пустой.
    """
    pieces: list[np.ndarray] = []
    seps: list[str] = []
    last = 0
    for position, sep in cuts:
        position = max(last + 1, min(len(audio), int(position)))
        if position <= last or position >= len(audio):
            # Разрез в самом начале или в самом конце записи: куска не даёт.
            continue
        pieces.append(audio[last:position])
        seps.append(sep)
        last = position
    if last < len(audio):
        pieces.append(audio[last:])
    elif seps:
        # Последний разрез лёг в самый конец: разделитель после него ни к
        # чему — за ним ничего не сказано.
        seps.pop()
    return pieces, seps


def _glue_tiny(pieces: list[np.ndarray], seps: list[str]) -> tuple[list[np.ndarray], list[str]]:
    """Приклеить куски короче `MIN_PIECE_S` к соседнему, не теряя разделитель.

    Щелчок или шум отдельной фразой модель не читает, а свою строку он бы
    съел. Поэтому обрывок звука уходит в следующий кусок: разрез перед ним и
    его разделитель остаются на месте, и пауза человека всё равно даёт новую
    строку. Последний такой обрывок приклеивается к предыдущему куску, потому
    что за ним текста уже нет.
    """
    limit = int(MIN_PIECE_S * SAMPLE_RATE)
    blocks = [
        (piece, seps[index] if index < len(seps) else "")
        for index, piece in enumerate(pieces)
    ]
    index = 0
    while len(blocks) > 1 and index < len(blocks):
        piece, _sep = blocks[index]
        if len(piece) >= limit:
            index += 1
            continue
        if index + 1 < len(blocks):
            # Приклеить к следующему: разрез перед обрывком и его разделитель
            # остаются, поэтому пауза перед обрывком не пропадает.
            next_piece, next_sep = blocks[index + 1]
            blocks[index + 1] = (np.concatenate([piece, next_piece]), next_sep)
            del blocks[index]
        else:
            # Обрывок в конце: уходит в предыдущий кусок, разделитель перед
            # ним пропадает — за обрывком ничего не сказано.
            previous_piece, previous_sep = blocks[index - 1]
            blocks[index - 1] = (np.concatenate([previous_piece, piece]), previous_sep)
            del blocks[index]
    out_pieces = [piece for piece, _sep in blocks]
    out_seps = [sep for _piece, sep in blocks][:-1]
    return out_pieces, out_seps
