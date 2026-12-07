"""Распознавание записи движком tinyasr.

Движок один: tinyasr (см. `dictation/tinyasr_model.py`). Он быстрый и лёгкий,
поэтому прежний движок убран в `_архив` — две параллельные реализации в
рабочем коде не нужны.

Запись уходит в движок целиком: он сам делит её по паузам и возвращает слова
с таймкодами. Разбивка на строки и абзацы считается по промежуткам между
кусками — те же пороги 2 с и 6 с, что были раньше (`dictation/pauses.py`).

Если движок не поднялся или упал, `transcribe` бросает `EngineError` с
причиной: приложение пишет её в журнал, показывает в трее, а запись остаётся
на диске в WAV. Молчаливой подмены другим движком нет — он больше не
поставляется.
"""
from __future__ import annotations

import threading
from collections.abc import Callable

import numpy as np

from dictation import tinyasr_model
from dictation.cleanup import load_fillers, remove_fillers
from dictation.pauses import gaps_between_spans, join_parts, separators
from dictation.tinyasr_model import piece_span, piece_text


class EngineError(RuntimeError):
    """Движок распознавания недоступен или упал. Причина — в тексте."""


def _keep_text_as_is(text: str) -> str:
    """Заглушка вместо удаления слов-паразитов: отдаёт текст как распознал движок."""
    return text


def _log(message: str) -> None:
    """Строка о движке в журнал приложения (`dictation.log`).

    Пишется тем же журналом, что и остальное приложение: без неё пропажа
    движка выглядит как «нажал — ничего не произошло», и причину искать
    негде.
    """
    from dictation import config  # noqa: PLC0415
    from dictation.main import log_line  # noqa: PLC0415

    log_line(config.CONFIG_PATH.parent, message)


def compose_tinyasr_text(
    pieces: list[list[dict[str, float | str]]],
    pause_newline_s: float = 2.0,
    pause_paragraph_s: float = 6.0,
) -> str:
    """Текст из кусков tinyasr с разбивкой по паузам между ними.

    tinyasr возвращает слова с временами, поэтому пауза считается не по
    звуку, а по таймкодам: конец последнего слова куска и начало первого
    слова следующего. Дальше — те же пороги, что были раньше: 2 с — новая
    строка, 6 с — новый абзац.
    """
    texts: list[str] = []
    spans: list[tuple[float, float]] = []
    for piece in pieces:
        text = piece_text(piece)
        span = piece_span(piece)
        if not text or span is None:
            continue
        texts.append(text)
        spans.append(span)
    if not texts:
        return ""
    gaps = gaps_between_spans(spans)
    seps = separators(gaps, pause_newline_s, pause_paragraph_s)
    return join_parts(texts, seps)


def describe_breaks(
    pieces: list[list[dict[str, float | str]]],
    pause_newline_s: float = 2.0,
    pause_paragraph_s: float = 6.0,
) -> str:
    """Строка о разрывах по паузам для журнала: где и какой разделитель.

    Без неё не видно, почему текст вышел одной строкой там, где человек
    молчал: то ли пауза не нашлась, то ли порог выше её длины.
    """
    spans = [
        span
        for span in (piece_span(piece) for piece in pieces if piece_text(piece))
        if span is not None
    ]
    gaps = gaps_between_spans(spans)
    seps = separators(gaps, pause_newline_s, pause_paragraph_s)
    described = [
        f"{start:.1f} с — "
        + ("новый абзац" if sep == "\n\n" else "новая строка")
        for (start, _end), sep in zip(spans[1:], seps)
        if sep
    ]
    return ", ".join(described) or "ни одного"


class Transcriber:
    def __init__(
        self,
        cpu_threads: int = 0,
        remove_fillers_enabled: bool = True,
        pause_newline_s: float = 2.0,
        pause_paragraph_s: float = 6.0,
    ) -> None:
        self._remove_fillers = remove_fillers_enabled
        self._fillers = load_fillers() if remove_fillers_enabled else []
        # Пороги пауз: сколько молчания рождает новую строку и новый абзац
        # (см. `pauses`). Ноль у любого — эта ступень не ставится.
        self.pause_newline_s = max(0.0, float(pause_newline_s))
        self.pause_paragraph_s = max(0.0, float(pause_paragraph_s))
        self._lock = threading.Lock()
        self._device = "cpu"
        self._model = None
        # Почему движка нет. Пусто — движок на месте.
        self.load_error: str | None = None
        try:
            self._model = tinyasr_model.get_model(threads=cpu_threads or 4)
        except Exception as exc:  # noqa: BLE001 — приложение должно остаться живым
            self.load_error = f"{type(exc).__name__}: {exc}"
            _log(f"движок tinyasr не загружен: {self.load_error}")
            _log(
                "без движка диктовка продолжает писать звук в файл, "
                "но текста не будет — проверьте models/tinyasr"
            )

    @property
    def device(self) -> str:
        return self._device

    @property
    def available(self) -> bool:
        return self._model is not None

    def runtime_label(self) -> str:
        if self._model is not None:
            return self._model.runtime_label()
        return "tinyasr: движок не загружен"

    def _postprocess(self, text: str) -> str:
        text = text.strip()
        if self._remove_fillers and text:
            # Временно отключено 2026-12-07 по просьбе человека: смотрим, как справляется
            # сам движок. Включать отсюда: вернуть вызов remove_fillers, настройка
            # remove_fillers не трогается.
            # text = remove_fillers(text, self._fillers)
            text = _keep_text_as_is(text)
        return text

    def transcribe(
        self,
        audio: np.ndarray,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> str:
        """Распознать запись целиком и расставить строки по паузам.

        `on_progress` получает (1, 1) в конце: сколько кусков будет — заранее
        неизвестно, движок решает это сам, но панель должна увидеть, что
        работа дошла до конца, а не повисла.

        Движка нет или он упал — `EngineError` с причиной. Запись к этому
        моменту уже сохранена вызывающим кодом в WAV.
        """
        model = self._model
        if model is None:
            raise EngineError(self.load_error or "движок tinyasr не загружен")
        if not len(audio):
            return ''
        with self._lock:
            try:
                pieces = model.transcribe_pieces(audio)
            except Exception as exc:  # noqa: BLE001 — причина нужна человеку
                reason = f"{type(exc).__name__}: {exc}"
                _log(f"движок tinyasr упал на записи: {reason}")
                raise EngineError(reason) from exc
            text = compose_tinyasr_text(
                pieces, self.pause_newline_s, self.pause_paragraph_s
            )
            _log(
                "разрывы по паузам (tinyasr): "
                + describe_breaks(pieces, self.pause_newline_s, self.pause_paragraph_s)
            )
        if on_progress is not None:
            try:
                on_progress(1, 1)
            except Exception:
                pass
        return self._postprocess(text)
