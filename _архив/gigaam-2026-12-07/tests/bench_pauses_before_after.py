"""Замер: пакетная нарезка по паузам до и после правки, на живых записях.

Старый путь повторён здесь как был в transcriber до правки: куски до 30 с
(`chunking.split` + `merge_pieces`), разделители только на стыках кусков.
Новый путь — настоящий `Transcriber.transcribe`. Модель одна и та же, веса
грузятся один раз.
"""
import sys
import time
import wave

sys.path.insert(0, r'D:\tools\my-old-transcribator')

import numpy as np  # noqa: E402

from dictation import chunking  # noqa: E402
from dictation.chunking import format_text  # noqa: E402
from dictation.pauses import find_pauses, join_parts, piece_bounds, separators  # noqa: E402
from dictation.recorder import SAMPLE_RATE as SR  # noqa: E402
from dictation.transcriber import Transcriber  # noqa: E402

RECORDINGS = [
    (r'D:\tools\my-old-transcribator\записи\2026-12-01_18-32-17.wav', "51,9 с, паузы 6,4 и 7,9"),
    (r'D:\tools\my-old-transcribator\записи\2026-12-01_16-04-46.wav', "33,8 с, паузы 2,1 / 2,2 / 4,6"),
    (r'D:\tools\my-old-transcribator\записи\2026-12-01_13-57-38.wav', "14,1 с, пауза 3,7"),
]


def load(path: str) -> np.ndarray:
    with wave.open(path, 'rb') as handle:
        rate = handle.getframerate()
        data = np.frombuffer(handle.readframes(handle.getnframes()), dtype=np.int16)
    audio = data.astype(np.float32) / 32768.0
    if rate != SR:
        grid = np.arange(int(len(audio) * SR / rate)) / SR
        audio = np.interp(grid, np.arange(len(audio)) / rate, audio).astype(np.float32)
    return audio


def old_separators(audio, pieces, model, newline_s=2.0, paragraph_s=6.0):
    """Как было: пауза видна только на стыке кусков."""
    bounds = piece_bounds(pieces)
    reach = int((paragraph_s + 1.0) * SR)
    gaps = []
    for (_start_a, end_a), (start_b, _end_b) in zip(bounds, bounds[1:]):
        window_start = max(0, end_a - reach)
        window_end = min(len(audio), start_b + reach)
        local = find_pauses(audio[window_start:window_end], SR)
        best = 0.0
        for begin, finish, length in local:
            begin_count = window_start + begin * SR
            finish_count = window_start + finish * SR
            if finish_count >= end_a - SR * 0.3 and begin_count <= start_b + SR * 0.3:
                best = max(best, length)
        gaps.append(best)
    return separators(gaps, newline_s, paragraph_s)


def old_transcribe(transcriber, audio):
    pieces = chunking.merge_pieces(chunking.split(audio, SR), SR)
    parts = []
    recognize = 0.0
    for piece in pieces:
        started = time.monotonic()
        parts.append(format_text(transcriber._recognize(piece)) if len(piece) else '')
        recognize += time.monotonic() - started
    seps = old_separators(audio, pieces, transcriber._model_name)
    text = format_text(join_parts(parts, seps))
    return text, len(pieces), seps, recognize


def counts(text):
    lines = text.split("\n")
    nonempty = [line for line in lines if line.strip()]
    blanks = sum(1 for line in lines[1:-1] if not line.strip())
    return len(nonempty), blanks


def main():
    transcriber = Transcriber(model="v3_e2e_rnnt", cpu_threads=6, remove_fillers_enabled=False)
    print(f"модель: {transcriber.runtime_label()}")
    for path, note in RECORDINGS:
        audio = load(path)
        print("\n" + "=" * 100)
        print(f"{path.split(chr(92))[-1]} — {note}, {len(audio)/SR:.1f} с")
        started = time.monotonic()
        old_text, old_pieces, old_seps, old_recognize = old_transcribe(transcriber, audio)
        old_total = time.monotonic() - started
        started = time.monotonic()
        new_text = transcriber.transcribe(audio)
        new_total = time.monotonic() - started
        new_pieces, new_seps = transcriber._split_detail(audio)
        old_lines, old_blanks = counts(old_text)
        new_lines, new_blanks = counts(new_text)
        print(f"БЫЛО:  кусков {old_pieces}, разделители {old_seps}, строк {old_lines}, "
              f"пустых {old_blanks}, распознавание {old_recognize:.2f} с, всего {old_total:.2f} с")
        print(f"СТАЛО: кусков {len(new_pieces)}, разделители {new_seps}, строк {new_lines}, "
              f"пустых {new_blanks}, распознавание {new_total:.2f} с")
        print(f"прирост времени: {new_total - old_total:+.2f} с "
              f"({(new_total / old_total - 1) * 100:+.0f}% к прежнему, всего)")
        # Где встали разрывы: начало каждого следующего куска.
        offset = 0
        places = []
        for piece, sep in zip(new_pieces[:-1], new_seps):
            offset += len(piece)
            if sep:
                places.append(f"{offset / SR:.1f} с ({'абзац' if sep == chr(10) * 2 else 'строка'})")
        print(f"разрывы по паузам: {', '.join(places) or 'ни одного'}")
        print("текст БЫЛО:\n" + old_text.replace("\n", "⏎\n"))
        print("текст СТАЛО:\n" + new_text.replace("\n", "⏎\n"))


if __name__ == "__main__":
    main()
