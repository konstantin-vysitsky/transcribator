"""Замер tinyasr на оставшихся записях: скорость, память, расхождение.

    .venv\\Scripts\\python.exe tests\\measure_tinyasr.py

Меряет тот же путь, что в приложении (`Transcriber`), и отдельно чистый
проход движка. Тексты не печатаются: только номера файлов и числа. Результат
кладётся в `docs/tinyasr-замер.json` (в git не попадает) и печатается сводкой.
"""
from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dictation import tinyasr_model  # noqa: E402
from dictation.transcriber import Transcriber  # noqa: E402


def read_wav(path: Path) -> np.ndarray:
    import wave

    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate()
        data = handle.readframes(handle.getnframes())
    pcm = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
    if rate != 16000:
        count = int(round(len(pcm) * 16000 / rate))
        pcm = np.interp(np.linspace(0, len(pcm) - 1, count), np.arange(len(pcm)), pcm).astype(np.float32)
    return pcm


def normalize(text: str) -> list[str]:
    cleaned = "".join(ch if (ch.isalnum() or ch in " -") else " " for ch in str(text).lower().replace("ё", "е"))
    return cleaned.replace("-", " ").split()


def wer(reference: str, hypothesis: str) -> float:
    ref = normalize(reference)
    hyp = normalize(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, rword in enumerate(ref, start=1):
        cur = [i]
        for j, hword in enumerate(hyp, start=1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (0 if rword == hword else 1)))
        prev = cur
    return prev[-1] / len(ref)


def rss_mb() -> float:
    import psutil

    return psutil.Process().memory_info().rss / (1024 * 1024)


def main() -> int:
    files = sorted((ROOT / "записи").glob("*.wav"))
    print(f"записей: {len(files)}")
    base = rss_mb()
    started = time.perf_counter()
    transcriber = Transcriber(remove_fillers_enabled=False, pause_newline_s=2.0, pause_paragraph_s=6.0)
    load_s = time.perf_counter() - started
    if not transcriber.available:
        print(f"движок не загрузился: {transcriber.load_error}")
        return 1
    memory_mb = rss_mb() - base
    print(f"загрузка {load_s:.2f} с, память после загрузки +{memory_mb:.0f} МБ (процесс {rss_mb():.0f} МБ)")

    rows = []
    for index, path in enumerate(files, start=1):
        audio = read_wav(path)
        duration = len(audio) / tinyasr_model.SAMPLE_RATE
        started = time.perf_counter()
        text = transcriber.transcribe(audio)
        elapsed = time.perf_counter() - started
        rows.append(
            {
                "file": path.name,
                "duration_s": round(duration, 1),
                "time_s": round(elapsed, 2),
                "rtf": round(elapsed / duration, 3) if duration else 0.0,
                "chars": len(text),
                "wer_vs_txt": round(
                    wer(path.with_suffix(".txt").read_text(encoding="utf-8", errors="replace"), text), 3
                )
                if path.with_suffix(".txt").exists()
                else None,
            }
        )
        print(
            f"{index:2d}/{len(files)} {path.stem} {duration:6.1f} с → {elapsed:5.2f} с "
            f"RTF {rows[-1]['rtf']:.3f}",
            flush=True,
        )

    rtf_values = [row["rtf"] for row in rows]
    wer_values = [row["wer_vs_txt"] for row in rows if row["wer_vs_txt"] is not None]
    summary = {
        "files": len(rows),
        "audio_s": round(sum(row["duration_s"] for row in rows), 1),
        "total_s": round(sum(row["time_s"] for row in rows), 1),
        "median_rtf": round(statistics.median(rtf_values), 3),
        "min_rtf": round(min(rtf_values), 3),
        "max_rtf": round(max(rtf_values), 3),
        "median_wer_vs_txt": round(statistics.median(wer_values), 3),
        "load_s": round(load_s, 2),
        "memory_delta_mb": round(memory_mb),
        "process_rss_mb": round(rss_mb()),
        "rows": rows,
    }
    out = ROOT / "docs" / "tinyasr-замер.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in summary.items() if key != "rows"}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
