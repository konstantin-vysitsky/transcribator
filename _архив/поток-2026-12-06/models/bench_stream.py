"""Потоковые модели на настоящей записи: текст, скорость, задержка.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe models\\bench_stream.py [файл.wav ...]

Без аргументов берутся записи из папки «записи» вместе с сохранённым текстом GigaAM.
Кормим звук кусками по 100 мс, как он придёт с микрофона, и смотрим,
что модель говорит по ходу. Печатает финальный текст, время на секунду звука
и задержку «прозвучало — появилось в тексте».
"""

from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

import numpy as np
import sherpa_onnx
from sherpa_onnx.lib._sherpa_onnx import (
    OnlineModelConfig,
    OnlineRecognizerConfig,
    OnlineTransducerModelConfig,
)
from sherpa_onnx.lib._sherpa_onnx import OnlineRecognizer as _Recognizer

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
CHUNK_S = 0.1
SAMPLE_RATE = 16000

TONE = ROOT / "sherpa-onnx-streaming-t-one-russian-2025-09-08"
ZIP = ROOT / "sherpa-onnx-streaming-zipformer-small-ru-vosk-int8-2025-08-16"


def build(kind: str, threads: int) -> sherpa_onnx.OnlineRecognizer:
    if kind == "tone":
        return sherpa_onnx.OnlineRecognizer.from_t_one_ctc(
            tokens=str(TONE / "tokens.txt"),
            model=str(TONE / "model.onnx"),
            num_threads=threads,
            # Это не частота звука микрофона, а частота мел-признаков,
            # с которой обучена модель (16 кГц, признаков 80). Указать 8 —
            # в лог сыпались сообщения о пересчёте в 8 кГц.
            sample_rate=16000,
            feature_dim=80,
            decoding_method="greedy_search",
            provider="cpu",
        )
    model_config = OnlineModelConfig(
        transducer=OnlineTransducerModelConfig(
            encoder=str(ZIP / "encoder.int8.onnx"),
            decoder=str(ZIP / "decoder.onnx"),
            joiner=str(ZIP / "joiner.int8.onnx"),
        ),
        tokens=str(ZIP / "tokens.txt"),
        num_threads=threads,
        model_type="zipformer2",
    )
    config = OnlineRecognizerConfig(
        feat_config=sherpa_onnx.FeatureExtractorConfig(
            sampling_rate=16000, feature_dim=80
        ),
        model_config=model_config,
        enable_endpoint=False,
        decoding_method="greedy_search",
    )
    recognizer = sherpa_onnx.OnlineRecognizer()
    recognizer.recognizer = _Recognizer(config)
    recognizer.config = config
    return recognizer


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        assert wf.getframerate() == SAMPLE_RATE, wf.getframerate()
        assert wf.getnchannels() == 1
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
    return pcm.astype(np.float32) / 32768.0


def run(kind: str, recognizer: sherpa_onnx.OnlineRecognizer, audio: np.ndarray) -> dict:
    stream = recognizer.create_stream()
    step = int(CHUNK_S * SAMPLE_RATE)
    pieces = [audio[i : i + step] for i in range(0, len(audio), step)]
    first_text_at: float | None = None
    fed_s = 0.0
    last_partial = ""
    began = time.perf_counter()
    texts_seen: list[tuple[float, str]] = []
    for index, piece in enumerate(pieces):
        stream.accept_waveform(SAMPLE_RATE, piece)
        fed_s += len(piece) / SAMPLE_RATE
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
        partial = recognizer.get_result(stream).strip()
        if partial and partial != last_partial:
            last_partial = partial
            texts_seen.append((fed_s, partial))
            if first_text_at is None:
                first_text_at = fed_s
        # Держим темп настоящего микрофона: от этого зависит задержка.
        target = (index + 1) * CHUNK_S
        behind = target - (time.perf_counter() - began)
        if behind > 0:
            time.sleep(behind)
    # Хвост: добиваем тишиной, чтобы модель дописала последние слова.
    tail = np.zeros(int(0.6 * SAMPLE_RATE), dtype=np.float32)
    stream.accept_waveform(SAMPLE_RATE, tail)
    while recognizer.is_ready(stream):
        recognizer.decode_stream(stream)
    text = recognizer.get_result(stream).strip()
    elapsed = time.perf_counter() - began
    # Задержка после конца речи — сколько ждать, пока текст окончательный.
    quiet_ended = time.perf_counter()
    stream.accept_waveform(SAMPLE_RATE, np.zeros(int(0.3 * SAMPLE_RATE), dtype=np.float32))
    while recognizer.is_ready(stream):
        recognizer.decode_stream(stream)
    tail_latency = time.perf_counter() - quiet_ended
    return {
        "text": text,
        "rtf": elapsed / max(0.001, len(audio) / SAMPLE_RATE),
        "first_text_s": first_text_at,
        "tail_s": tail_latency,
        "updates": len(texts_seen),
    }


def wer(ref: str, hyp: str) -> float:
    import re

    def words(s: str) -> list[str]:
        s = s.lower().replace("ё", "е")
        return re.findall(r"[а-яa-z0-9]+", s)

    r, h = words(ref), words(hyp)
    if not r:
        return 0.0
    table = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        previous, table[0] = table[0], i
        for j in range(1, len(h) + 1):
            cost = 0 if r[i - 1] == h[j - 1] else 1
            current = min(table[j] + 1, table[j - 1] + 1, previous + cost)
            previous, table[j] = table[j], current
    return table[len(h)] / len(r)


def main() -> None:
    args = [Path(a) for a in sys.argv[1:]]
    if not args:
        folder = PROJECT / "записи"
        files = sorted(
            (p for p in folder.glob("*.wav") if p.with_suffix(".txt").exists()),
            key=lambda p: p.stat().st_size,
            reverse=True,
        )[:4]
        args = files
    models = ["tone", "zipformer"]
    threads = 6
    recognizers = {name: build(name, threads) for name in models}
    for path in args:
        audio = read_wav(path)
        ref_path = path.with_suffix(".txt")
        ref = ref_path.read_text(encoding="utf-8") if ref_path.exists() else ""
        print(f"\n=== {path.name}  {len(audio)/SAMPLE_RATE:.1f} с")
        if ref:
            print(f"  GigaAM: {ref.strip()[:180]}")
        for name in models:
            result = run(name, recognizers[name], audio)
            score = wer(ref, result["text"]) if ref else float("nan")
            first = result["first_text_s"]
            print(
                f"  {name:<10} rtf={result['rtf']:.2f}  первое слово на {first if first is None else round(first,1)} с"
                f"  правок={result['updates']}  WER={score:.2f}"
            )
            print(f"  {'':<10} {result['text'][:180]}")


if __name__ == "__main__":
    main()
