"""Замер двух движков на записях: GigaAM (как в проекте) и tinyasr (dll напрямую).

Сырой прогон: без обработки через ИИ и без удаления слов-паразитов. Оба движка
сравниваются с сохранёнными рядом .txt — это расшифровки GigaAM, иногда уже
после чистки, поэтому ориентир, а не эталон. Ориентир GigaAM на тех же файлах
считается так же, и сравнение выходит парным.

Тексты расшифровок никуда не печатаются и не сохраняются: только номера
файлов, цифры и признаки ошибок.

    .venv\\Scripts\\python.exe tests\\measure_engines.py
    .venv\\Scripts\\python.exe tests\\measure_engines.py --load-only gigaam
"""
from __future__ import annotations

import argparse
import ctypes
import glob
import json
import os
import statistics
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

REC_DIR = ROOT / "записи"
TINYASR_DIR = Path(r"D:\tools\tinyasr")
DLL = TINYASR_DIR / "target" / "release" / "tinyasr.dll"
MODEL = TINYASR_DIR / "models" / "en-ru-uk.tzf"
VAD = TINYASR_DIR / "models" / "silero_vad.onnx"
LANG = "ru"
BEAM = 4


# ---------------------------------------------------------------- нормализация


def normalize(text: str) -> list[str]:
    """Слова для сравнения: строчные, ё→е, без пунктуации."""
    text = str(text).lower().replace("ё", "е")
    out = []
    for ch in text:
        out.append(ch if (ch.isalnum() or ch in " -\n") else " ")
    words = []
    for word in "".join(out).replace("-", " ").split():
        words.append(word)
    return words


def wer(reference: str, hypothesis: str) -> float:
    """Доля расхождений по словам (Levenshtein / длина эталона)."""
    ref = normalize(reference)
    hyp = normalize(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, rword in enumerate(ref, start=1):
        cur = [i]
        for j, hword in enumerate(hyp, start=1):
            cost = 0 if rword == hword else 1
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1] / len(ref)


# ---------------------------------------------------------------- tinyasr


class TinyASR:
    """Минимальная обёртка над dll: один проход по всему файлу, beam 4."""

    def __init__(self, dll: Path, model: Path, vad: Path, threads: int = 4) -> None:
        self._lib = ctypes.WinDLL(str(dll))
        lib = self._lib
        lib.tinyasr_version.restype = ctypes.c_uint32
        lib.tinyasr_load.restype = ctypes.c_void_p
        lib.tinyasr_load.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t,
        ]
        lib.tinyasr_set_threads.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.tinyasr_file_new.restype = ctypes.c_void_p
        lib.tinyasr_file_new.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_float), ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_uint32,
        ]
        lib.tinyasr_file_next.argtypes = [ctypes.c_void_p]
        lib.tinyasr_file_next.restype = ctypes.c_char_p
        lib.tinyasr_file_lang.argtypes = [ctypes.c_void_p]
        lib.tinyasr_file_lang.restype = ctypes.c_char_p
        lib.tinyasr_file_free.argtypes = [ctypes.c_void_p]
        asr = model.read_bytes()
        vad_bytes = vad.read_bytes()
        err = ctypes.create_string_buffer(512)
        self._models = lib.tinyasr_load(asr, len(asr), vad_bytes, len(vad_bytes), err, 512)
        if not self._models:
            raise RuntimeError(f"tinyasr_load: {err.value.decode('utf-8', 'replace')}")
        lib.tinyasr_set_threads(self._models, threads)

    @property
    def version(self) -> int:
        return int(self._lib.tinyasr_version())

    def transcribe(self, audio: np.ndarray) -> list[list[dict]]:
        """Куски файла: [[{text,start,end}, ...], ...]."""
        pcm = np.ascontiguousarray(np.asarray(audio, dtype=np.float32))
        handle = self._lib.tinyasr_file_new(
            self._models,
            pcm.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            len(pcm),
            LANG.encode(),
            BEAM,
        )
        if not handle:
            raise RuntimeError("tinyasr_file_new вернул NULL")
        pieces = []
        try:
            while True:
                raw = self._lib.tinyasr_file_next(handle)
                if not raw:
                    break
                pieces.append(json.loads(raw.decode("utf-8")))
        finally:
            self._lib.tinyasr_file_free(handle)
        return pieces


# ---------------------------------------------------------------- ввод-вывод


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate()
        channels = handle.getnchannels()
        data = handle.readframes(handle.getnframes())
    pcm = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        pcm = pcm.reshape(-1, channels).mean(axis=1)
    if rate != 16000:
        count = int(round(len(pcm) * 16000 / rate))
        pcm = np.interp(
            np.linspace(0, len(pcm) - 1, count), np.arange(len(pcm)), pcm
        ).astype(np.float32)
    return pcm


def rss_mb() -> float:
    import psutil

    return psutil.Process().memory_info().rss / (1024 * 1024)


def load_only(engine: str) -> None:
    """Время загрузки и память одного движка в чистом процессе."""
    time.sleep(0.2)
    base = rss_mb()
    started = time.perf_counter()
    if engine == "gigaam":
        from dictation.onnx_model import get_model

        get_model("v3_e2e_rnnt", threads=6)
    else:
        TinyASR(DLL, MODEL, VAD)
    elapsed = time.perf_counter() - started
    print(json.dumps({"engine": engine, "load_s": round(elapsed, 3),
                      "rss_delta_mb": round(rss_mb() - base, 1),
                      "rss_mb": round(rss_mb(), 1)}, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--load-only", choices=("gigaam", "tinyasr"))
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "tinyasr-замер.json")
    args = parser.parse_args()
    if args.load_only:
        load_only(args.load_only)
        return

    wavs = sorted(REC_DIR.glob("*.wav"))
    print(f"файлов: {len(wavs)}", flush=True)

    # GigaAM — тем же путём, что в приложении: Transcriber с нарезкой по паузам.
    from dictation.transcriber import Transcriber

    started = time.perf_counter()
    gigaam = Transcriber(
        model="v3_e2e_rnnt",
        cpu_threads=6,
        remove_fillers_enabled=False,
        pause_newline_s=2.0,
        pause_paragraph_s=6.0,
    )
    print(f"GigaAM загружен за {time.perf_counter() - started:.3f} с", flush=True)

    started = time.perf_counter()
    tiny = TinyASR(DLL, MODEL, VAD, threads=4)
    print(f"tinyasr загружен за {time.perf_counter() - started:.3f} с, версия {tiny.version}",
          flush=True)

    rows = []
    for index, path in enumerate(wavs, start=1):
        audio = read_wav(path)
        duration = len(audio) / 16000
        reference = ""
        txt = path.with_suffix(".txt")
        if txt.exists():
            reference = txt.read_text(encoding="utf-8", errors="replace")

        started = time.perf_counter()
        gigaam_text = gigaam.transcribe(audio)
        gigaam_s = time.perf_counter() - started

        started = time.perf_counter()
        pieces = tiny.transcribe(audio)
        tiny_s = time.perf_counter() - started
        tiny_text = " ".join(
            str(word.get("text", "")) for piece in pieces for word in piece
        )

        row = {
            "file": path.name,
            "duration_s": round(duration, 1),
            "gigaam_s": round(gigaam_s, 2),
            "tinyasr_s": round(tiny_s, 2),
            "gigaam_rtf": round(gigaam_s / duration, 3) if duration else 0.0,
            "tinyasr_rtf": round(tiny_s / duration, 3) if duration else 0.0,
            "wer_gigaam_vs_txt": round(wer(reference, gigaam_text), 3),
            "wer_tinyasr_vs_txt": round(wer(reference, tiny_text), 3),
            "wer_tinyasr_vs_gigaam": round(wer(gigaam_text, tiny_text), 3),
            "ref_words": len(normalize(reference)),
            "gigaam_words": len(normalize(gigaam_text)),
            "tinyasr_words": len(normalize(tiny_text)),
            "tinyasr_pieces": len(pieces),
        }
        rows.append(row)
        print(
            f"{index:2d}/40 {path.stem}  {duration:5.1f}с  "
            f"G {gigaam_s:5.2f}с RTF {row['gigaam_rtf']:.3f} WER {row['wer_gigaam_vs_txt']:.2f} | "
            f"T {tiny_s:5.2f}с RTF {row['tinyasr_rtf']:.3f} WER {row['wer_tinyasr_vs_txt']:.2f}"
            f"{'  ⚠ пусто' if not tiny_text.strip() else ''}"
            f"{'  ⚠ мало' if row['ref_words'] and row['tinyasr_words'] < 0.5 * row['ref_words'] else ''}",
            flush=True,
        )

    def median(key: str) -> float:
        values = [row[key] for row in rows if row["ref_words"] or key != "wer_gigaam_vs_txt"]
        return round(statistics.median(values), 3) if values else 0.0

    summary = {
        "files": len(rows),
        "audio_s": round(sum(row["duration_s"] for row in rows), 1),
        "median_wer_gigaam_vs_txt": median("wer_gigaam_vs_txt"),
        "median_wer_tinyasr_vs_txt": median("wer_tinyasr_vs_txt"),
        "median_wer_tinyasr_vs_gigaam": median("wer_tinyasr_vs_gigaam"),
        "median_gigaam_rtf": median("gigaam_rtf"),
        "median_tinyasr_rtf": median("tinyasr_rtf"),
        "total_gigaam_s": round(sum(row["gigaam_s"] for row in rows), 1),
        "total_tinyasr_s": round(sum(row["tinyasr_s"] for row in rows), 1),
        "worst5_tinyasr": sorted(rows, key=lambda r: -r["wer_tinyasr_vs_txt"])[:5],
        "worst5_gigaam": sorted(rows, key=lambda r: -r["wer_gigaam_vs_txt"])[:5],
        "empty_tinyasr": [row["file"] for row in rows if not row["tinyasr_words"]],
        "half_lost_tinyasr": [
            row["file"] for row in rows
            if row["ref_words"] and row["tinyasr_words"] < 0.5 * row["ref_words"]
        ],
        "rows": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nСВОДКА", json.dumps(
        {k: v for k, v in summary.items() if k not in ("rows", "worst5_tinyasr", "worst5_gigaam")},
        ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
