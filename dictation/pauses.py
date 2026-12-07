"""Разбивка распознанного текста на строки и абзацы по паузам в речи.

Паузы теперь приходят от движка tinyasr: он возвращает слова с таймкодами
`start`/`end` и сам делит запись на куски по паузам. Промежуток между концом
последнего слова куска и началом первого слова следующего — это и есть
молчание, по нему работают те же пороги, что были у GigaAM.

Две ступени:

- пауза `pause_newline_s` и дольше — новая строка (один перевод строки);
- пауза `pause_paragraph_s` и дольше — новая строка после пустой строки
  (два перевода): это уже смена мысли, а не просто вдох.

Паузы на вдох-выдох (меньше `pause_newline_s`) новых строк не дают вовсе.

Пороги — в `config.json` (`pause_newline_s`, `pause_paragraph_s`). Ноль у
любого из них выключает эту ступень.

Поиск пауз по звуку (окна громкости, `find_pauses`) ушёл вместе с GigaAM в
`_архив/gigaam-2026-12-07`: tinyasr даёт таймкоды сам, и второй меры паузы в
рабочем коде не осталось.
"""
from __future__ import annotations

# Поправка на края речи: слово кончается чуть раньше, чем человек замолкает,
# и начинается чуть позже, чем молчание кончилось. Без неё пауза 1,9 с у
# движка читалась бы как «меньше двух» и не давала строки.
EDGE_GRACE_S = 0.2

# Разделители в готовом тексте.
NEWLINE = "\n"
PARAGRAPH = "\n\n"


def gaps_between_spans(
    spans: list[tuple[float, float]],
    grace_s: float = EDGE_GRACE_S,
) -> list[float]:
    """Паузы между кусками по их таймкодам: конец одного, начало другого.

    Так меряет паузу tinyasr: он возвращает слова с временами, и промежуток
    между последним словом куска и первым словом следующего — это и есть
    молчание. Поправка та же с двух сторон: на края речи.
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
    """Кусок текста по абзацам: то, что разделено пустой строкой."""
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
