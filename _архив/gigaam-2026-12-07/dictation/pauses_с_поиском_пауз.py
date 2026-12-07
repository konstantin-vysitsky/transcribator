"""Разбивка распознанного текста на строки и абзацы по паузам в речи.

GigaAM думает быстрее, чем человек говорит, и куски записи, которые она
распознаёт (`chunking.split` — от 8 до 30 секунд), почти никогда не совпадают
с паузами человека. Поэтому паузы ищутся по самому звуку: где человек молчит
дольше порога, там в тексте начинается новая строка.

Две ступени:

- пауза `pause_newline_s` и дольше — новая строка (один перевод строки);
- пауза `pause_paragraph_s` и дольше — новая строка после пустой строки
  (два перевода): это уже смена мысли, а не просто вдох.

Паузы на вдох-выдох (меньше `pause_newline_s`) новых строк не дают вовсе:
именно они и «э-э» заполняют речь, и на них строки не должны появляться.

Пороги — в `config.json` (`pause_newline_s`, `pause_paragraph_s`). Ноль у
любого из них выключает эту ступень.

Ступень текста = кусок записи. Текст, который вернула модель на кусок,
остаётся одной строкой; переход между кусками решает пауза на их стыке.
"""
from __future__ import annotations

import numpy as np

# Длина окна, по которому меряется громкость: 20 мс — короче любого слова.
WINDOW_S = 0.02
# Поправка на края речи: человек ещё договаривает последний звук и уже
# начинает следующий, а окно считается тишиной чуть раньше. Без поправки
# пауза в три секунды на слух выходила бы короче. Плюс доля разборчивого
# звука на краю (20 мс с каждого), иначе намеренный разрез ровно на 3,5 с
# читался бы как 3,45.
EDGE_GRACE_S = 0.2
# Речь — это окна выше чем четверть обычной громкой речи записи. Шум
# комнаты (в записях fifine на нём стоит 1–4 % шкалы) в это не проходит,
# а тихое окончание слова — проходит.
SPEECH_SHARE = 0.25
# Заглушение разборчивого звука под порогом: в живых записях остаются
# щелчки и шорохи на 1–2 % шкалы, и пауза между ними не видна. Где
# разборчивого звука нет, там ничего не теряется.
CLEAR_MASK = 0.01

# Разделители в готовом тексте.
NEWLINE = "\n"
PARAGRAPH = "\n\n"


def speech_threshold(audio: np.ndarray, sample_rate: int = 16000) -> float:
    """Громкость, выше которой окно считается речью.

    Считается по самой записи: у разных микрофонов речь разной громкости, а
    полная шкала к тихой речи не имеет отношения. Берётся громкое место
    записи (девяноста пятый процентиль окон — это речь, а не шум и не
    щелчок), и порог ставится на четверть от него. Ниже 1,5 % шкалы порог
    не опускается: совсем тихое — это уже шум комнаты.
    """
    levels = window_levels(audio, sample_rate)
    if not len(levels):
        return 0.0
    loud = float(np.percentile(levels, 95))
    return max(loud * SPEECH_SHARE, 0.015)


def window_levels(audio: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
    """Громкость каждого окна записи (средний модуль звука)."""
    if len(audio) == 0:
        return np.zeros(0, dtype=np.float32)
    window = max(1, int(WINDOW_S * sample_rate))
    count = len(audio) // window
    if count == 0:
        return np.zeros(0, dtype=np.float32)
    trimmed = audio[: count * window].astype(np.float32)
    blocks = trimmed.reshape(count, window)
    return np.abs(blocks).mean(axis=1)


def speech_windows(
    audio: np.ndarray,
    sample_rate: int = 16000,
    gap_s: float = 0.5,
) -> np.ndarray:
    """Какие окна записи — речь (длиннее `len(audio) // окно`).

    Порог общий на всю запись, и в тихом месте он может оказаться низковат:
    тогда между словами остаются кусочки из одного-двух окон, и пауза
    рвётся. Поэтому короткие тихие промежутки (короче `gap_s`) дозаливаются
    речью: слово так не потерять — внутри слова тишина не длиннее 20–30 мс,
    а пауза, ради которой всё и делается, в разы длиннее.
    """
    levels = window_levels(audio, sample_rate)
    if not len(levels):
        return np.zeros(0, dtype=bool)
    loud = levels > speech_threshold(audio, sample_rate)
    limit = max(1, int(gap_s / WINDOW_S))
    index = 0
    while index < len(loud):
        if loud[index]:
            index += 1
            continue
        start = index
        while index < len(loud) and not loud[index]:
            index += 1
        # Тихий промежуток внутри записи короче предела — это не пауза.
        if start > 0 and index < len(loud) and index - start <= limit:
            loud[start:index] = True
    return loud.astype(bool)


def find_pauses(
    audio: np.ndarray,
    sample_rate: int = 16000,
    min_pause_s: float = 0.5,
) -> list[tuple[float, float, float]]:
    """Паузы в записи: (начало, конец, длительность) в секундах.

    Пауза — подряд идущие тихие окна длиной хотя бы `min_pause_s`. Тишина
    на самых краях записи паузой не считается: это не разрыв речи.
    """
    loud = speech_windows(audio, sample_rate, gap_s=0.0)
    if not len(loud) or not loud.any():
        return []
    window = WINDOW_S
    pauses: list[tuple[float, float, float]] = []
    index = 0
    while index < len(loud):
        if loud[index]:
            index += 1
            continue
        start = index
        while index < len(loud) and not loud[index]:
            index += 1
        end = index
        if end >= len(loud):
            # Хвост записи — не пауза между речью.
            break
        length = (end - start) * window + 2 * EDGE_GRACE_S
        if length >= min_pause_s:
            pauses.append((start * window, end * window, round(length, 2)))
    return pauses


def words_in_piece(piece: np.ndarray, sample_rate: int = 16000) -> int:
    """Сколько кусков речи (слов) в куске записи.

    Речь — окна выше порога. Тишина между словами не считается, а слова,
    разделённые короткой тишиной, считаются за два: точность здесь не
    важна, важно, был ли в куске вообще голос.
    """
    levels = window_levels(piece, sample_rate)
    if not len(levels):
        return 0
    loud = levels > speech_threshold(piece, sample_rate)
    groups = 0
    inside = False
    for flag in loud:
        if flag and not inside:
            groups += 1
        inside = bool(flag)
    return groups


def split_by_time(audio: np.ndarray, sample_rate: int, step_s: float) -> list[int]:
    """Разрезы для текста по времени: где можно поставить разрыв.

    Запись режется на куски по `step_s` секунд, и разрез сдвигается к
    самому тихому месту рядом: резать посреди слова нельзя.
    """
    total = len(audio)
    step = int(step_s * sample_rate)
    if step <= 0:
        return []
    window = max(1, int(WINDOW_S * sample_rate))
    cuts: list[int] = []
    position = step
    while position < total:
        low = max(0, position - int(2.0 * sample_rate))
        high = min(total, position + int(2.0 * sample_rate))
        quietest = position
        best = None
        for place in range(low, max(low + 1, high), window):
            piece = audio[place:place + window]
            level = float(np.abs(piece).mean()) if len(piece) else 0.0
            if best is None or level < best:
                best = level
                quietest = place
        cuts.append(quietest)
        position = quietest + step
    return cuts


def piece_bounds(pieces: list[np.ndarray]) -> list[tuple[int, int]]:
    """Начало и конец каждого куска в отсчётах: куски идут подряд."""
    bounds: list[tuple[int, int]] = []
    offset = 0
    for piece in pieces:
        bounds.append((offset, offset + len(piece)))
        offset += len(piece)
    return bounds


def gap_seconds(
    bounds: list[tuple[int, int]],
    pauses: list[tuple[float, float, float]],
    sample_rate: int = 16000,
) -> list[float]:
    """Пауза на стыке соседних кусков. `len(bounds) - 1` значений."""
    gaps: list[float] = []
    for (_start_a, end_a), (start_b, _end_b) in zip(bounds, bounds[1:]):
        best = 0.0
        for pause_start, pause_end, length in pauses:
            # Пауза, которая целиком лежит на стыке двух кусков: кусок
            # режется по самому тихому месту, и его край может попасть в
            # середину паузы.
            begin = pause_start * sample_rate
            finish = pause_end * sample_rate
            if finish >= end_a - sample_rate * 0.2 and begin <= start_b + sample_rate * 0.2:
                best = max(best, length)
        gaps.append(best)
    return gaps


def gaps_between_spans(
    spans: list[tuple[float, float]],
    grace_s: float = EDGE_GRACE_S,
) -> list[float]:
    """Паузы между кусками по их таймкодам: конец одного, начало другого.

    Так меряет паузу tinyasr: он возвращает слова с временами, и промежуток
    между последним словом куска и первым словом следующего — это и есть
    молчание. Поправка на края речи та же, что у `find_pauses`: слово
    кончается чуть раньше, чем замолкает человек, и это не должна быть
    разница между «пауза 1,9 с» и «пауза 2,1 с».
    """
    gaps: list[float] = []
    for (_start_a, end_a), (start_b, _end_b) in zip(spans, spans[1:]):
        gaps.append(max(0.0, start_b - end_a + 2 * grace_s))
    return gaps


def separators(gaps: list[float], newline_s: float, paragraph_s: float) -> list[str]:
    """Чем кончается каждый кусок, кроме последнего: пусто, `\\n` или `\\n\\n`."""
    out: list[str] = []
    for gap in gaps:
        if paragraph_s > 0 and gap >= paragraph_s:
            out.append(PARAGRAPH)
        elif newline_s > 0 and gap >= newline_s:
            out.append(NEWLINE)
        else:
            out.append("")
    return out


def join_parts(parts: list[str], seps: list[str]) -> str:
    """Склеить куски текста, ставя между ними разделители.

    Пустой кусок — это тишина, которую модель не признала речью (или не
    прочитала вовсе). Он ничего не добавляет к тексту, но и не стирает
    разбивку: если самый длинный разделитель оказался по соседству с
    пустым куском, он переносится через него. Иначе ``['a', '', 'b']`` с
    разделителями «абзац» и «строка» дали бы ``'a\\nb'`` — абзац пропал бы
    из-за одного пустого куска.
    """
    # Между каждым непустым куском — самый сильный разделитель из
    # оказавшихся в промежутке; пустые куски его не съедают.
    out = ""
    pending = ""
    for index, part in enumerate(parts):
        sep = seps[index] if index < len(seps) else ""
        part = (part or "").strip()
        if not part:
            # Пустой кусок: его разделитель переходит к следующему тексту,
            # а если текста за ним нет — пропадает вместе с пустотой.
            if len(sep) > len(pending):
                pending = sep
            continue
        if out:
            out += pending or " "
        out += part
        pending = sep
    return out.rstrip()


def normalize(text: str) -> str:
    """Убрать пробелы вокруг переводов строк, не трогая сами разбивки."""
    lines = [line.strip() for line in str(text).replace("\r\n", "\n").split("\n")]
    # Хвостовые пустые строки не нужны, ведущие — тоже.
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def blocks(text: str) -> list[str]:
    """Абзацы текста: то, что разделено пустой строкой."""
    return [block for block in normalize(text).split(PARAGRAPH) if block.strip()]


def rebuild(edited: list[str], original: str) -> str:
    """Вернуть разбивку распознанного на обработанный текст.

    Модель переписывает текст и её разбивку сохранять не заставляем:
    обработка идёт по каждому абзацу отдельно, поэтому модели известно,
    сколько их. Каждый ответ модели — свой абзац, и абзацы встают по
    местам распознанных. Пустой ответ (модель ничего не прислала) не
    оставляет дыры, лишние ответы пристраиваются в конец, чтобы ничего не
    потерялось.
    """
    source = blocks(original)
    if not source:
        return normalize("".join(edited))
    out: list[str] = []
    for index, _block in enumerate(source):
        piece = edited[index] if index < len(edited) else ""
        if piece.strip():
            out.append(piece.strip())
    for extra in edited[len(source) :]:
        if extra.strip():
            out.append(extra.strip())
    if not out and edited:
        return normalize("".join(edited))
    return PARAGRAPH.join(normalize(part) for part in out)
