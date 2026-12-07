"""Нарезка длинной записи на куски для распознавания.

Модель GigaAM обучена на коротких фразах. Если подать ей запись целиком —
несколько минут подряд, — она не выдаёт текст: обработка идёт, но результата
нет, и снаружи это выглядит как зависание. Короткие фразы при этом работают
нормально, поэтому поломка проявлялась только на длинной диктовке.

Резать по паузам, а не по секундам: разрез посреди слова теряет его окончание.
Внутри окна ищется самое тихое место — там шанс разорвать фразу наименьший.
"""
from __future__ import annotations

import numpy as np

from dictation import pauses

# Границы куска. Меньше — теряется контекст и растёт число прогонов модели;
# больше — падает качество и растёт время на кусок.
MIN_CHUNK_S = 8.0
MAX_CHUNK_S = 30.0
# Длина куска, когда текст делится по паузам: тридцать секунд, как и
# прежде, но начало куска ставится на конце речи (см. `merge_pieces`).
GROUP_S = 30.0
# Хвост короче этого прицепляется к предыдущему куску: без контекста
# модель читает его хуже.
SHORT_TAIL_S = 5.0
# Запись короче этого идёт в модель целиком: резать нечего.
SINGLE_CHUNK_S = 32.0
# Шаг поиска тишины и длина окна оценки громкости.
PROBE_S = 0.02
# Куски короче этого отбрасываются: обычно это остаток тишины в конце.
MIN_KEEP_S = 0.5


def _level(audio: np.ndarray, start: int, window: int) -> float:
    piece = audio[start:start + window]
    if len(piece) == 0:
        return 1.0
    return float(np.mean(np.abs(piece)))


def find_cuts(audio: np.ndarray, sample_rate: int) -> list[int]:
    """Позиции разрезов в отсчётах. Пустой список — резать не нужно."""
    total = len(audio)
    min_step = int(MIN_CHUNK_S * sample_rate)
    max_step = int(MAX_CHUNK_S * sample_rate)
    window = max(1, int(PROBE_S * sample_rate))

    cuts: list[int] = []
    position = 0
    while total - position > max_step:
        limit = position + max_step
        # Ищем самое тихое место от минимальной длины куска до предела.
        best_position = position + min_step
        best_level: float | None = None
        probe = position + min_step
        while probe < limit:
            level = _level(audio, probe, window)
            if best_level is None or level < best_level:
                best_level = level
                best_position = probe
            probe += window
        if best_position <= position:
            break
        cuts.append(best_position)
        position = best_position
    return cuts


def split(audio: np.ndarray, sample_rate: int) -> list[np.ndarray]:
    """Разбить запись на куски. Короткую возвращает одним куском."""
    if len(audio) <= int(SINGLE_CHUNK_S * sample_rate):
        return [audio] if len(audio) else []

    pieces: list[np.ndarray] = []
    previous = 0
    for cut in find_cuts(audio, sample_rate):
        pieces.append(audio[previous:cut])
        previous = cut
    pieces.append(audio[previous:])

    minimum = int(MIN_KEEP_S * sample_rate)
    return [piece for piece in pieces if len(piece) >= minimum]


def join_texts(parts: list[str]) -> str:
    """Склеить распознанные куски в один текст.

    Пробелы и повторы пробелов убираются: модель на границе куска может начать
    или закончить текст пробелом, а лишние пробелы в середине заметны.
    """
    text = " ".join(part.strip() for part in parts if part and part.strip())
    while "  " in text:
        text = text.replace("  ", " ")
    return text


def merge_pieces(pieces: list[np.ndarray], sample_rate: int) -> list[np.ndarray]:
    """Куски для модели: их немного, и паузы попадают внутрь, а не на стык.

    Куски режутся по времени и на живых записях выходили по десять-пятнадцать
    секунд: шесть кусков на сто четырнадцать секунд. Чем больше кусков, тем
    больше стыков — а паузу на стыке не видит ни один кусок, и разбивка её
    теряет.

    Здесь пустые места между речью не выбрасываются, а остаются в кусках,
    и куски собираются по `GROUP_S` секунд: кусок кончается там, где кончил
    говорить человек, и следующая пауза целиком попадает в следующее
    начало — её и увидит разбивка. Последний кусок короче `SHORT_TAIL_S`
    прицепляется к предыдущему: короткий хвост без контекста модель читает
    хуже.

    Куски идут подряд и одеялом покрывают запись; их хвосты и начала (по
    резу слова) остаются внутри соседних кусков — так пауза не оказывается
    ровно на стыке.
    """
    if len(pieces) < 2:
        return list(pieces)
    stops = [0]
    for index in range(1, len(pieces)):
        start = sum(len(part) for part in pieces[:index])
        piece = pieces[index - 1]
        loud = np.flatnonzero(pauses.speech_windows(piece, sample_rate))
        stops.append(start + int(loud[-1] + 1) if len(loud) else stops[-1])
    total = sum(len(part) for part in pieces)
    group = int(GROUP_S * sample_rate)
    starts: list[int] = [0]
    position = group
    for stop in stops[1:]:
        position = max(position, stop)
        if position < total:
            starts.append(position)
            position = position + group
    merged: list[np.ndarray] = []
    for index, begin in enumerate(starts):
        finish = starts[index + 1] if index + 1 < len(starts) else total
        merged.append(_join(pieces, begin, finish))
    if len(merged) > 1 and len(merged[-1]) < int(SHORT_TAIL_S * sample_rate):
        merged[-2] = np.concatenate([merged[-2], merged[-1]])
        merged.pop()
    return merged


def _join(pieces: list[np.ndarray], begin: int, finish: int) -> np.ndarray:
    """Звук от `begin` до `finish` по склейке кусков."""
    parts: list[np.ndarray] = []
    offset = 0
    for piece in pieces:
        low = max(begin, offset)
        high = min(finish, offset + len(piece))
        if high > low:
            parts.append(piece[low - offset : high - offset])
        offset += len(piece)
        if offset >= finish:
            break
    if not parts:
        return np.zeros(0, dtype=pieces[0].dtype if pieces else np.float32)
    if len(parts) == 1:
        return parts[0]
    return np.concatenate(parts)


# Модель отдаёт текст без знаков и заглавных букв. По словам, после которых
# предложение почти наверняка кончилось, ставится точка, а следующее слово
# пишется с большой.
_SENTENCE_ENDS = (
    "вопрос",
    "ответ",
    "задача",
    "спасибо",
    "понял",
    "поняла",
    "конечно",
    "хорошо",
    "ладно",
    "давай",
    "всё",
    "все",
)


def format_text(text: str, final: bool = True) -> str:
    """Собрать распознанное в предложения.

    Модель GigaAM возвращает строчные буквы без знаков. Собранный текст с
    точкой и большой буквой читается как обычная диктовка, и доводить
    его руками после вставки больше не нужно.

    `final=False` — для потокового распознавания: текст ещё будет расти,
    и точка на конце врала бы, что фраза кончилась.

    Разбивка на строки и абзацы, которую ставит `pauses`, остаётся:
    предложения собираются только внутри строки. Пробелы, которыми модель
    обвешивает кусок, уходят вместе с ними.
    """
    lines = [line.split() for line in text.replace("\r\n", "\n").split("\n")]
    if not any(lines):
        return ""
    structured = "\n" in text
    result: list[str] = []
    for words in lines:
        if not words:
            # Пустая строка между абзацами — часть разбивки, а не мусор.
            if structured:
                result.append("")
            continue
        # Речь без пауз ушла бы одной строкой, поэтому после слов, которыми
        # фраза почти наверняка кончается, ставится точка.
        finished: list[str] = []
        for word in words:
            if finished and finished[-1].rstrip(".,!?").lower() in _SENTENCE_ENDS:
                finished[-1] = finished[-1].rstrip(",.") + "."
                word = word[0].upper() + word[1:]
            finished.append(word)
        line = " ".join(finished)
        result.append(line[0].upper() + line[1:])
    out = "\n".join(result).strip("\n")
    if final and out and out[-1] not in ".!?":
        out += "."
    return out