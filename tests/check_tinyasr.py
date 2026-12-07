"""Проверка движка tinyasr: загрузка, текст, паузы, отказ и уведомление.

    .venv\\Scripts\\python.exe tests\\check_tinyasr.py

Что проверяется:

- dll и модели на месте, движок грузится и представляется в журнале;
- если какого-то файла нет — сразу «ПРОВАЛЕНО: нет файла <имя>», без traceback;
- отсутствие модели проверяется настоящим: файл временно убирается с места
  (первым сценарием, до всех остальных);
- известная запись из папки «записи» расшифровывается, текст не пустой и
  расходится с сохранённой расшифровкой не больше чем наполовину. Записи
  только читаются, ничего в папку не пишется;
- паузы по таймкодам кусков дают новую строку и новый абзац: 2 с — строка,
  6 с — абзац;
- движок упал на живой записи — EngineError с причиной в журнале;
- в трее есть уведомление о неработающем движке;
- в настройках и меню нет второго движка и переключателя.

Тексты расшифровок не печатаются: только цифры.
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dictation import config, tinyasr_model  # noqa: E402
from dictation.transcriber import EngineError, Transcriber, compose_tinyasr_text  # noqa: E402

FAILURES: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("  ок   " if condition else "  ПЛОХО ") + name + ("" if condition else f" {detail}"))
    if not condition:
        FAILURES.append(name)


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
    """Слова для сравнения: строчные, ё→е, без пунктуации."""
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


def make_piece(words: list[tuple[str, float, float]]) -> list[dict[str, float | str]]:
    return [{"text": text, "start": start, "end": end} for text, start, end in words]


def test_pause_rules() -> None:
    """Паузы по таймкодам: 2 с — строка, 6 с — абзац, меньше 2 с — пробел."""
    print("паузы по таймкодам кусков:")
    pieces = [
        make_piece([("Первая", 0.0, 0.5), ("фраза", 0.6, 1.0)]),
        # Пауза 1.0 → 3.0: 2.0 с плюс поправка на края 0.4 = 2.4 — новая строка.
        make_piece([("Вторая", 3.0, 3.5), ("фраза", 3.6, 4.0)]),
        # Пауза 4.0 → 12.0: 8.0 с — новый абзац.
        make_piece([("Третья", 12.0, 12.5)]),
        # Пауза 12.5 → 13.5: 1.0 с — остаётся пробелом.
        make_piece([("Четвёртая", 13.5, 14.0)]),
    ]
    text = compose_tinyasr_text(pieces, pause_newline_s=2.0, pause_paragraph_s=6.0)
    check("новая строка после паузы 2,4 с", text.count("\n") >= 1, repr(text[:30]))
    check("новый абзац после паузы 8,4 с", "\n\n" in text, repr(text[:30]))
    check("всего два разрыва", text.count("\n") == 3, text.count("\n"))
    check("без порогов разбивки нет", "\n" not in compose_tinyasr_text(pieces, 0.0, 0.0))
    check(
        "пустые куски не съедают разбивку",
        compose_tinyasr_text([*pieces[:1], make_piece([]), *pieces[1:]], 2.0, 6.0).count("\n") == 3,
    )


def test_known_recording() -> None:
    """Настоящая запись: движок читает её целиком, быстрее реального времени."""
    print("известная запись:")
    recordings = ROOT / "записи"
    candidates = []
    for wav in recordings.glob("*.wav"):
        txt = wav.with_suffix(".txt")
        if not txt.exists():
            continue
        audio = read_wav(wav)
        duration = len(audio) / tinyasr_model.SAMPLE_RATE
        if 3.0 <= duration <= 120.0:
            candidates.append((wav, txt, audio, duration))
    if not candidates:
        print("       записей с расшифровкой нет — проверяется только загрузка")
        check("проверка загрузки движка", tinyasr_model.has_model())
        return

    wav, txt, audio, duration = sorted(candidates)[len(candidates) // 2]
    print(f"       запись {wav.name}, {duration:.1f} с")
    started = time.perf_counter()
    model = tinyasr_model.get_model(threads=4)
    load_s = time.perf_counter() - started
    check("движок загружен", model is not None)
    check("подпись движка", model.runtime_label().startswith("tinyasr/"), model.runtime_label())
    print(f"       загрузка {load_s:.2f} с")

    started = time.perf_counter()
    text = model.transcribe(audio)
    elapsed = time.perf_counter() - started
    print(f"       распознано за {elapsed:.2f} с, RTF {elapsed / duration:.3f}, знаков {len(text)}")
    check("текст не пустой", bool(text.strip()), "пусто")
    check("текст не короче 20 знаков", len(text) >= 20, f"{len(text)} знаков")
    check("быстрее реального времени", elapsed < duration, f"{elapsed:.2f} с")
    check("двойных пробелов нет", "  " not in text)
    divergence = wer(txt.read_text(encoding="utf-8", errors="replace"), text)
    print(f"       расхождение с сохранённой расшифровкой: {divergence:.2f}")
    check("расхождение меньше половины", divergence < 0.5, f"{divergence:.2f}")

    # Тот же путь, что в приложении: Transcriber с настоящими порогами пауз.
    transcriber = Transcriber(remove_fillers_enabled=False, pause_newline_s=2.0, pause_paragraph_s=6.0)
    full = transcriber.transcribe(audio)
    check("Transcriber вернул текст", bool(full.strip()), "пусто")
    check("подпись Transcriber", transcriber.runtime_label().startswith("tinyasr/"), transcriber.runtime_label())


def test_without_engine() -> None:
    """Модели движка нет на самом деле — понятная ошибка, не тишина.

    Файл модели временно убирается с места: проверяется настоящее отсутствие,
    а не подмена пути в константе. Приложение в этот момент должно остаться
    живым, сказать причину в журнал и в трей, а `transcribe` — бросить
    `EngineError`; запись при этом уже лежит в WAV.
    """
    print("движка нет (модель убрана с места):")
    target = tinyasr_model.model_path()
    hidden = target.with_name(target.name + ".на-время-проверки")
    original_path = config.CONFIG_PATH
    original_local = config.LOCAL_CONFIG_PATH
    tmp = tempfile.TemporaryDirectory()
    hidden.unlink(missing_ok=True)
    try:
        target.rename(hidden)
        tinyasr_model.clear_cache()
        config.CONFIG_PATH = Path(tmp.name) / "config.json"
        config.LOCAL_CONFIG_PATH = Path(tmp.name) / "config.local.json"
        check("файла модели правда нет", not target.exists())
        transcriber = Transcriber(remove_fillers_enabled=False)
        check("движок помечен недоступным", transcriber.available is False)
        check("причина записана", bool(transcriber.load_error), str(transcriber.load_error))
        raised = False
        try:
            transcriber.transcribe(np.zeros(1600, dtype=np.float32))
        except EngineError:
            raised = True
        check("transcribe говорит причиной, а не падает молча", raised)
        journal = Path(tmp.name) / "dictation.log"
        logged = journal.read_text(encoding="utf-8") if journal.exists() else ""
        check("отказ движка в журнале", "движок tinyasr не загружен" in logged, logged[:120])
        check("подсказка про папку с моделями", "models/tinyasr" in logged, logged[:200])
    finally:
        if hidden.exists():
            hidden.rename(target)
        tinyasr_model.clear_cache()
        config.CONFIG_PATH = original_path
        config.LOCAL_CONFIG_PATH = original_local
        tmp.cleanup()


def test_crash_on_recording() -> None:
    """Движок упал на записи — причина в журнале, запись не теряется."""
    print("сбой движка на записи:")

    class BrokenModel:
        def transcribe_pieces(self, _audio):
            raise RuntimeError("проверка: движок упал")

        def runtime_label(self):
            return "tinyasr/broken"

    original_path = config.CONFIG_PATH
    original_local = config.LOCAL_CONFIG_PATH
    tmp = tempfile.TemporaryDirectory()
    config.CONFIG_PATH = Path(tmp.name) / "config.json"
    config.LOCAL_CONFIG_PATH = Path(tmp.name) / "config.local.json"
    try:
        transcriber = Transcriber(remove_fillers_enabled=False)
        check("движок поднялся", transcriber.available is True)
        transcriber._model = BrokenModel()
        raised = False
        try:
            transcriber.transcribe(np.zeros(16000, dtype=np.float32))
        except EngineError as exc:
            raised = "проверка: движок упал" in str(exc)
        check("сбой отдан причиной", raised)
        journal = Path(tmp.name) / "dictation.log"
        logged = journal.read_text(encoding="utf-8") if journal.exists() else ""
        check("сбой движка в журнале", "упал на записи" in logged, logged[:120])
    finally:
        config.CONFIG_PATH = original_path
        config.LOCAL_CONFIG_PATH = original_local
        tmp.cleanup()


def test_tray_notification() -> None:
    """В трее есть уведомление о неработающем движке."""
    print("уведомление в трее:")
    from dictation.tray import TrayApp

    app = TrayApp.__new__(TrayApp)
    app._icon = None
    app._idle_tooltip = "Диктовка"
    app._activity = "idle"
    app.notify_engine_failed("нет dll")
    check("подсказка значка говорит о поломке", "НЕ работает" in app._idle_tooltip, app._idle_tooltip)


def test_no_second_engine() -> None:
    """Второго движка нет ни в настройках, ни в меню."""
    print("второй движок убран:")
    from dictation.tray import TrayApp

    cfg = config.load_config()
    check("в настройках нет поля engine", "engine" not in cfg, str(sorted(cfg))[:120])
    app = TrayApp.__new__(TrayApp)
    app._activity = "idle"
    app._activity_detail = ""
    app._runtime_info = "tinyasr/en-ru-uk, cpu"
    app._cpu_threads = 6
    app._hotkey_mode = "hold"
    app._autostart_enabled = False
    app._ai_enabled = False
    app._panel_style = "black"
    app._panel_theme = "auto"
    app._microphone = ""
    app._history = __import__("collections").deque(maxlen=3)
    app._history_lock = __import__("threading").Lock()
    labels = [str(item.text) for item in TrayApp._build_menu(app).items]
    check(
        "пункта переключения движка нет",
        not any(("движок" in label.lower()) or ("Распознавание" == label) for label in labels),
        labels,
    )


def preflight() -> bool:
    """Файлы движка на месте? Нет — «ПРОВАЛЕНО: нет файла <имя>», без traceback."""
    files = [
        ("dll", tinyasr_model.dll_path()),
        ("модель", tinyasr_model.model_path()),
        ("VAD", tinyasr_model.vad_path()),
    ]
    missing = [name for name, path in files if not path.exists()]
    if missing:
        for name in missing:
            print(f"ПРОВАЛЕНО: нет файла {name}")
        print("Что нужно и откуда взять — README, раздел «Движок распознавания: tinyasr».")
        return False
    print("  ок   файлы движка на месте")
    return True


def main() -> int:
    print("tinyasr:")
    if not preflight():
        return 1

    # Первым — настоящее отсутствие файла: движка нет, а приложение живо.
    test_without_engine()
    test_pause_rules()
    test_known_recording()
    test_crash_on_recording()
    test_tray_notification()
    test_no_second_engine()

    print()
    if FAILURES:
        print(f"ПРОВАЛЕНО: {len(FAILURES)} — {', '.join(FAILURES)}")
        return 1
    print("всё прошло")
    return 0


if __name__ == "__main__":
    sys.exit(main())
