"""Разбивка текста по паузам в речи: строки, абзацы и сохранение после ИИ.

Запуск: `.venv\\Scripts\\python.exe tests\\check_pauses.py`

Речи нет: проверяется то, что решает, где кончается строка и где — абзац,
на сделанном звуке (тишина и «речь» — чередование громкого и тихого) и на
сохранении разбивки после обработки через ИИ (запросы подменены).
Модель GigaAM не грузится, микрофон не трогается.

Порогов два (`config.json`):

- пауза 3,5 с и дольше — новая строка, один перевод;
- пауза 7 с и дольше — новый абзац, два перевода;
- пауза полсекунды (вдох, «э-э») — ничего.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from dictation import ai, config, pauses  # noqa: E402
from dictation.chunking import format_text  # noqa: E402
from dictation.pauses import join_parts, separators  # noqa: E402

SR = 16000
FAILURES: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f" {detail}"))
    if not ok:
        FAILURES.append(name)


def speech(seconds: float, level: float = 0.10) -> np.ndarray:
    """«Речь»: громкий ровный звук — паузой быть не должен."""
    return np.full(int(seconds * SR), level, dtype=np.float32)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * SR), dtype=np.float32)


def phrase(*parts: np.ndarray) -> np.ndarray:
    return np.concatenate(parts)


def test_thresholds() -> None:
    """Само правило: какие паузы дают что."""
    print("пороги:")
    newline_s, paragraph_s = 3.5, 7.0
    cases = [
        (0.5, ""),
        (1.0, ""),
        (2.0, ""),
        (3.0, ""),
        (3.5, "\n"),
        (4.0, "\n"),
        (6.9, "\n"),
        (7.0, "\n\n"),
        (8.0, "\n\n"),
    ]
    for gap, expected in cases:
        got = separators([gap], newline_s, paragraph_s)[0]
        check(
            f"пауза {gap:g} с → {'новая строка' if expected == chr(10) else ('новый абзац' if expected else 'ничего')}",
            got == expected,
            repr(got),
        )
    check(
        "пороги выключены — разбивки нет",
        separators([10.0], 0, 0) == [""],
        separators([10.0], 0, 0),
    )


def test_pause_finder() -> None:
    """Поиск пауз в звуке: их длина и место."""
    print("поиск пауз в звуке:")
    audio = phrase(
        speech(2.0), silence(3.6), speech(2.0), silence(0.5), speech(2.0), silence(8.0), speech(2.0)
    )
    found = pauses.find_pauses(audio, SR, min_pause_s=0.5)
    lengths = [length for _begin, _finish, length in found]
    print(f"       паузы: {lengths}")
    check("нашлись три паузы", len(found) == 3, lengths)
    check("короткая пауза найдена, но она ниже порога", any(0.4 < l < 1.2 for l in lengths), lengths)
    check("пауза 3,6 с измерена близко к правде", any(3.3 < l < 4.1 for l in lengths), lengths)
    check("пауза 8 с измерена близко к правде", any(7.7 < l < 8.5 for l in lengths), lengths)
    check("края записи за паузу не считаются", all(begin > 0 for begin, _f, _l in found), found)


def test_text_by_pauses() -> None:
    """Текст из записи: где строка, где абзац, где ничего."""
    print("текст по паузам:")
    cases = [
        (0.5, "Первая мысль вторая мысль", "ничего при паузе 0,5 с"),
        (3.6, "Первая мысль\nВторая мысль", "новая строка при паузе 3,6 с"),
        (8.0, "Первая мысль\n\nВторая мысль", "новый абзац при паузе 8 с"),
    ]
    for gap, expected, name in cases:
        seps = separators([gap], 3.5, 7.0)
        text = format_text(join_parts(["первая мысль", "вторая мысль"], seps))
        # Точка на конце предложения — отдельное дело; здесь смотрится
        # только разбивка.
        check(name, text.rstrip(".") == expected, repr(text))


def test_insert_keeps_lines() -> None:
    """Вставка через буфер получает настоящие переводы строк."""
    print("пустые строки доходят до вставки:")
    text = "Первая мысль.\n\nВторая мысль."
    captured: list[str] = []
    import dictation.paster as paster

    original_copy = paster.pyperclip.copy
    original_ctrl_v = paster._send_ctrl_v
    original_restore = paster.restore_foreground_window
    paster.pyperclip.copy = captured.append
    paster._send_ctrl_v = lambda: None
    paster.restore_foreground_window = lambda _hwnd: True
    try:
        ok, _enter = paster.paste_text(text, append_space=False)
    finally:
        paster.pyperclip.copy = original_copy
        paster._send_ctrl_v = original_ctrl_v
        paster.restore_foreground_window = original_restore
    check("вставка прошла", ok)
    check(
        "в буфере текст с двумя переводами строк",
        captured == [text],
        repr(captured),
    )
    check("переводы строк не превратились в пробелы", "\n\n" in (captured[0] if captured else ""))


def test_kept_after_ai() -> None:
    """После обработки через ИИ разбивка на абзацы остаётся."""
    print("разбивка после обработки ИИ:")
    recognized = "Первая мысль про задачу.\n\nВторая мысль про сроки."
    requests: list[str] = []

    def fake_request(text, _prompt, _headers, _base_url, _model, _timeout):
        requests.append(text)
        # Модель якобы склеила два абзаца в один ответ — так бывает.
        return "Модель переписала: " + " ".join(text.split()) + " (и приняла в расчёт обе части)", None

    original = ai._request
    ai._request = fake_request
    try:
        result, error = ai.process_text(recognized, "промпт", "key-1")
    finally:
        ai._request = original
    print(f"       запросов к модели: {len(requests)}")
    print(f"       ответ: {result!r}")
    check("ошибки нет", error is None, error)
    check("модель спросили про каждый абзац отдельно", len(requests) == 2, requests)
    check("абзацев в ответе два", len(pauses.blocks(result)) == 2, repr(result))
    check("между абзацами пустая строка", "\n\n" in result, repr(result))
    check(
        "первый абзац на месте",
        result.startswith("Модель переписала: Первая мысль"),
        repr(result[:60]),
    )

    # Модель вернула две строки вместо двух абзацев — абзацы всё равно
    # встают по местам распознанных.
    original = ai._request
    ai._request = lambda text, *a: (text.upper(), None)
    try:
        result, _error = ai.process_text(recognized, "промпт", "key-2")
    finally:
        ai._request = original
    check("разбивка держится и на простом ответе", result == recognized.upper(), repr(result))

    # Один абзац — один запрос, разбивать нечего.
    requests.clear()
    original = ai._request
    ai._request = fake_request
    try:
        one, _error = ai.process_text("Простая диктовка в одну строку.", "промпт", "key-3")
    finally:
        ai._request = original
    check("один абзац — один запрос", len(requests) == 1, requests)


def test_join_with_empty_piece() -> None:
    """Пустой кусок не съедает абзац и не превращает строку в абзац."""
    print("пустой кусок между текстами:")
    cases = [
        (["a", "", "b"], ["\n", "\n\n"], "a\n\nb", "абзац после пустого куска остался"),
        (["a", "", "b"], ["\n\n", "\n"], "a\n\nb", "абзац до пустого куска остался"),
        (["a", "b"], ["\n\n"], "a\n\nb", "пустых нет — как было"),
        (["a", "", "", "b"], ["\n", "\n\n", "\n"], "a\n\nb", "два пустых куска — самый сильный разделитель"),
        (["", "b"], ["\n\n"], "b", "пустой в начале не даёт перевода"),
        (["a", ""], ["\n"], "a", "пустой в конце не даёт перевода"),
    ]
    for parts, seps, expected, name in cases:
        got = join_parts(parts, seps)
        print(f"       {parts} + {seps} → {got!r}")
        check(name, got == expected, repr(got))


def test_journal_line() -> None:
    """Строка о паузах на стыках кусков попадает в журнал приложения."""
    print("строка о паузах в журнале:")
    tmp = tempfile.TemporaryDirectory()
    original_path = config.CONFIG_PATH
    original_local = config.LOCAL_CONFIG_PATH
    from dictation import transcriber as transcriber_module

    try:
        config.CONFIG_PATH = Path(tmp.name) / "config.json"
        config.LOCAL_CONFIG_PATH = Path(tmp.name) / "config.local.json"
        journal = Path(tmp.name) / "dictation.log"
        if journal.exists():
            journal.unlink()
        transcriber_module._log_pauses("паузы на стыках кусков (проверка): 30.0 с — пауза 4.5 с")
        text = journal.read_text(encoding="utf-8") if journal.exists() else ""
        print(f"       журнал: {text.strip()[:100]!r}")
        check("журнал появился", journal.exists(), str(journal))
        check("в журнале есть строка о паузах", "паузы на стыках кусков" in text, text[:200])
        check("в строке есть значение паузы", "4.5 с" in text, text[:200])
    finally:
        config.CONFIG_PATH = original_path
        config.LOCAL_CONFIG_PATH = original_local
        tmp.cleanup()


def test_ai_queue_stops() -> None:
    """Выключили ИИ — остаток очереди абзацев не уходит в модель."""
    print("очередь абзацев встаёт по выключению:")
    recognized = "Первый абзац.\n\nВторой абзац.\n\nТретий абзац."
    requests: list[str] = []
    stopped = {"value": False}

    def fake_request(text, _prompt, _headers, _base_url, _model, _timeout):
        requests.append(text)
        stopped["value"] = True
        return "переписано: " + " ".join(text.split()), None

    original = ai._request
    ai._request = fake_request
    try:
        result, error = ai.process_text(
            recognized, "промпт", "key-4", should_stop=lambda: stopped["value"]
        )
    finally:
        ai._request = original
    print(f"       запросов: {len(requests)}, ошибка: {error!r}")
    check("в модель ушёл один абзац, не три", len(requests) == 1, requests)
    check("наружу сказано «отменено»", error == ai.CANCELLED, error)
    check("вставлять будут распознанный текст", result == recognized, repr(result[:60]))

    # ИИ выключен ещё до первого абзаца — запросов нет вовсе.
    requests.clear()
    stopped["value"] = True
    original = ai._request
    ai._request = fake_request
    try:
        result, error = ai.process_text(
            recognized, "промпт", "key-5", should_stop=lambda: stopped["value"]
        )
    finally:
        ai._request = original
    check("выключенный ИИ не делает запросов", requests == [], requests)
    check("и отдаёт распознанное", result == recognized and error == ai.CANCELLED, (result, error))


def test_config_thresholds() -> None:
    """Пороги живут в config.json с разумными умолчаниями."""
    print("пороги в настройках:")
    tmp = tempfile.TemporaryDirectory()
    original_path = config.CONFIG_PATH
    original_local = config.LOCAL_CONFIG_PATH
    try:
        config.CONFIG_PATH = Path(tmp.name) / "config.json"
        config.LOCAL_CONFIG_PATH = Path(tmp.name) / "config.local.json"
        fresh = config.load_config()
        check("новая строка — 3,5 с", fresh["pause_newline_s"] == 3.5, fresh["pause_newline_s"])
        check("новый абзац — 7 с", fresh["pause_paragraph_s"] == 7.0, fresh["pause_paragraph_s"])
        fresh["pause_newline_s"] = 4.0
        fresh["pause_paragraph_s"] = 9.0
        config.save_config(fresh)
        again = config.load_config()
        check("правка запомнилась", again["pause_newline_s"] == 4.0 and again["pause_paragraph_s"] == 9.0)
        broken = config._clamp({"pause_newline_s": -5, "pause_paragraph_s": 999})
        check("отрицательный порог становится нулём", broken["pause_newline_s"] == 0.0)
        check("слишком большой порог ограничен", broken["pause_paragraph_s"] == 120.0)
    finally:
        config.CONFIG_PATH = original_path
        config.LOCAL_CONFIG_PATH = original_local
        tmp.cleanup()


def main() -> int:
    test_thresholds()
    test_pause_finder()
    test_text_by_pauses()
    test_insert_keeps_lines()
    test_kept_after_ai()
    test_join_with_empty_piece()
    test_journal_line()
    test_ai_queue_stops()
    test_config_thresholds()
    print()
    if FAILURES:
        print(f"ПРОВАЛЕНО: {len(FAILURES)}")
        for name in FAILURES:
            print(f"  - {name}")
        return 1
    print("Всё прошло.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
