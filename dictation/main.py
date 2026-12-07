from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import traceback
from collections.abc import Callable
from pathlib import Path

import numpy as np

from dictation import ai, app_paths, autostart, config
from dictation.hotkey import HotkeyListener, format_hotkey_label
from dictation.single_instance import wait_single_instance
from dictation.remote_trigger import UdpToggleServer
from dictation.paster import capture_foreground_window, paste_text, window_info
from dictation.prompt import load_prompt
from dictation.prompt_editor import set_logger as set_editor_logger
from dictation.recorder import SAMPLE_RATE, Recorder, peak_percent
from dictation.recording_store import RecordingStore
from dictation.sounds import quiet_beep_start, quiet_beep_stop
from dictation.status_panel import set_logger as set_panel_logger
from dictation.timing import (
    TranscribeTimer,
    estimate_transcribe_seconds,
    record_speed_sample,
)
from dictation.transcriber import EngineError, Transcriber

LOG_NAME = "dictation.log"

# Журнал пишут несколько потоков: микрофон, модель, вставка. Одна строка
# должна лечь целиком, а не перемешаться с соседней.
_LOG_LOCK = threading.Lock()

def log_line(project_root: Path, message: str) -> None:
    """Записать строку в журнал приложения.

    Приложение запускается без консоли, и без журнала у него нет ни одного
    способа сказать, что оно не поднялось. Нажатие горячей клавиши при этом
    выглядит как «ничего не произошло», и причину искать негде.
    """
    try:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        # многострочные сообщения (traceback) пишутся с отступом под временем,
        # иначе строки теряют привязку к событию и журнал читается как разные
        lines = str(message).splitlines() or [""]
        with _LOG_LOCK:
            with (project_root / LOG_NAME).open("a", encoding="utf-8") as handle:
                handle.write(f"{stamp}  {lines[0]}\n")
                for extra in lines[1:]:
                    handle.write(f"{' ' * 21}{extra}\n")
    except Exception:  # noqa: BLE001 — журнал не должен ронять диктовку
        pass


def finish_ai(
    *,
    text: str,
    raw_text: str,
    project_root: Path,
    ai_enabled: Callable[[], bool],
    should_stop: Callable[[], bool],
    log: Callable[[str], None],
    tray_app: object | None = None,
) -> tuple[str, str | None, bool]:
    """Обработать распознанный текст через ИИ и решить, что вставлять.

    Возвращает (текст для вставки, ошибка, был ли текст обработан). Три
    исхода, которыми жил человек:

    - обработка отменена на ходу (`ai.CANCELLED`): очередь абзацев не
      дошла до конца, вставляем распознанное — и об этом строка в журнале;
    - ответ пришёл, а обработку выключили, пока ждали: тоже распознанное;
    - обработка не удалась: вставляем распознанное и говорим причину.

    Отдельная функция, чтобы это можно было проверить без микрофона,
    панели и настоящего запроса: подменяется только `ai.process_text`.
    """
    use_ai = ai_enabled()
    cfg = config.load_config()
    try:
        result, error = ai.process_text(
            text,
            prompt=load_prompt(project_root),
            api_key=str(cfg.get("ai_api_key", "")),
            base_url=str(cfg.get("ai_base_url", ai.DEFAULT_BASE_URL)),
            model=str(cfg.get("ai_model", ai.DEFAULT_MODEL)),
            timeout_s=float(cfg.get("ai_timeout_s", ai.DEFAULT_TIMEOUT_S)),
            should_stop=should_stop,
        )
    except Exception as exc:  # noqa: BLE001 — диктовка не должна теряться
        result, error = text, f"ошибка обработки: {exc.__class__.__name__}"
    if tray_app is not None:
        finish_stage = getattr(tray_app, "finish_ai_stage", None)
        if finish_stage is not None:
            finish_stage(recovered=error is None)
    if error == ai.CANCELLED:
        log("обработка через ИИ отменена на ходу: вставляю распознанный текст")
        print("Обработку отменили: вставляю распознанное")
        return raw_text, None, False
    if not ai_enabled():
        log("обработка через ИИ выключена во время запроса: вставляю распознанный текст")
        print("Обработку выключили во время запроса: вставляю распознанное")
        return raw_text, None, False
    if error is not None:
        print(f"Обработка через ИИ не удалась ({error}), вставляю как есть")
        log(f"обработка через ИИ не удалась: {error}")
        return result, error, use_ai
    print("Текст обработан через ИИ")
    return result, None, use_ai


def _short(text: str, limit: int = 120) -> str:
    """Кусок текста для журнала: длинное режем, чтобы журнал не пух."""
    collapsed = " ".join(str(text).split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1] + "…"


def _install_crash_logging(project_root: Path) -> None:
    """Записать в журнал причину падения, а не оставить после себя тишину.

    Приложение живёт в трее и консоли не имеет, а запускается оно через
    `spawn_tray.py`, где stderr никто не читает. Поэтому необработанное
    исключение раньше уносило процесс целиком, не оставив в журнале ни
    строки: последняя запись — удачная диктовка, дальше обрыв, и по журналу
    невозможно было понять ни что случилось, ни когда. Именно так диктовка
    «спонтанно отключилась» в ночь на 28 октября.

    Ловим оба пути: главный поток (sys.excepthook) и фоновые
    (threading.excepthook) — распознавание идёт в отдельном потоке, и его
    падение выглядело бы ровно так же.
    """

    def _format(exc_type, exc, tb, where: str) -> str:
        text = "".join(traceback.format_exception(exc_type, exc, tb)).rstrip()
        return f"СБОЙ {where}: {exc_type.__name__}: {exc}\n{text}"

    def _main_hook(exc_type, exc, tb) -> None:
        log_line(project_root, _format(exc_type, exc, tb, "главного потока"))
        # Прежнее поведение всё же не молчит там, где stderr всё-таки есть
        # (запуск из консоли при разработке).
        sys.__excepthook__(exc_type, exc, tb)

    def _thread_hook(args) -> None:
        if args.exc_type is SystemExit:
            return
        where = f"потока «{args.thread.name if args.thread else '?'}»"
        log_line(project_root, _format(args.exc_type, args.exc_value, args.exc_traceback, where))

    sys.excepthook = _main_hook
    threading.excepthook = _thread_hook


def _ensure_std_streams(project_root: Path) -> None:
    """Дать оконной сборке куда писать: консоли у неё нет.

    PyInstaller в оконном режиме оставляет `sys.stdout` и `sys.stderr`
    пустыми. Первый же `print` в этом состоянии — исключение, и приложение
    умирает, не начав работать. Вывод уходит в тот же файл, что и у запуска
    из исходников: `dictation-stderr.log` рядом с exe.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        stream = (project_root / "dictation-stderr.log").open(
            "a", encoding="utf-8", buffering=1
        )
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def _transcribe_files(paths: list[Path], project_root: Path) -> int:
    """Распознать готовые WAV без микрофона и трея (проверка сборки).

    Нужно, чтобы собранный exe можно было проверить на настоящих записях:
    движок и модели те же, что в диктовке, но запуск не занимает микрофон и
    не мешает работающему приложению. Результат — строки в `dictation.log`
    рядом с exe.
    """
    from dictation import recording_store

    cfg = config.load_config()
    log_line(project_root, "проверка сборки: распознавание готовых записей")
    try:
        from dictation.recorder import input_devices

        devices = input_devices()
        names = ", ".join(str(item.get("name", item)) for item in devices[:3])
        log_line(
            project_root,
            f"аудиовход: устройств {len(devices)}" + (f": {names}" if names else " — ни одного"),
        )
    except Exception as exc:  # noqa: BLE001 — проверка звука не должна мешать распознаванию
        log_line(project_root, f"аудиовход недоступен: {type(exc).__name__}: {exc}")

    transcriber = Transcriber(
        cpu_threads=cfg["cpu_threads"],
        remove_fillers_enabled=cfg.get("remove_fillers", True),
        pause_newline_s=float(cfg.get("pause_newline_s", 2.0)),
        pause_paragraph_s=float(cfg.get("pause_paragraph_s", 6.0)),
    )
    if transcriber.available:
        log_line(project_root, f"движок распознавания: {transcriber.runtime_label()}")
    else:
        log_line(project_root, f"движок распознавания НЕ загружен: {transcriber.load_error}")

    failed = 0
    for raw_path in paths:
        path = Path(raw_path)
        audio = recording_store.load(path)
        if audio is None:
            log_line(project_root, f"не прочитать запись: {path}")
            failed += 1
            continue
        log_line(project_root, f"распознаю {path.name} ({len(audio) / SAMPLE_RATE:.1f} с)")
        try:
            text = transcriber.transcribe(audio)
        except EngineError as exc:
            log_line(project_root, f"движок отказал на {path.name}: {exc}")
            failed += 1
            continue
        log_line(project_root, f"распознано {path.name}: {text}")
        print(f"--- {path.name} ---\n{text}")
    return 1 if failed or not transcriber.available else 0


def main() -> None:
    # До разбора аргументов: `argparse` пишет ошибки в stderr, а у оконной
    # сборки его нет.
    _ensure_std_streams(app_paths.app_root())

    parser = argparse.ArgumentParser(description="Голосовой ввод (диктовка)")
    parser.add_argument("--config", type=Path, default=None, help="Путь к config.json")
    parser.add_argument(
        "--tray",
        action="store_true",
        help="Иконка в системном трее (без окна консоли)",
    )
    parser.add_argument(
        "--parent-pid",
        type=int,
        default=None,
        help="Сначала дождаться выхода этого процесса (перезапуск из сборки)",
    )
    parser.add_argument(
        "--transcribe",
        type=Path,
        nargs="+",
        action="extend",
        default=None,
        metavar="WAV",
        help="Распознать готовые WAV и выйти (диагностика сборки)",
    )
    args = parser.parse_args()
    if args.config is not None:
        config.CONFIG_PATH = args.config.resolve()

    # До всего остального: иначе первое же исключение ниже унесёт процесс и
    # не оставит в журнале ни строки (см. _install_crash_logging).
    _install_crash_logging(config.CONFIG_PATH.parent)

    if args.transcribe:
        # Ни трея, ни горячей клавиши, ни запрета на второй экземпляр: проверка
        # не должна мешать работающей диктовке.
        sys.exit(_transcribe_files(args.transcribe, config.CONFIG_PATH.parent))

    if args.parent_pid is not None:
        # Перезапуск из сборки: прежний экземпляр ещё держит запрет.
        from launch_helper import wait_for_process_exit

        wait_for_process_exit(args.parent_pid)

    if not wait_single_instance():
        # Второй экземпляр молча выходит — а снаружи это выглядит как
        # «приложение не отвечает». Пишем причину в журнал.
        log_line(config.CONFIG_PATH.parent, "второй экземпляр уже запущен, выход")
        return

    cfg = config.load_config()
    project_root = config.CONFIG_PATH.parent
    # В сборке окна консоли нет, и единственное лицо приложения — значок в
    # трее. Двойной щелчок по exe Launch без аргументов обязан поднять трей,
    # иначе программа молча живёт без единого видимого признака.
    use_tray = args.tray or app_paths.is_frozen()
    busy = threading.Event()
    log_line(project_root, "запуск приложения")

    # Панель и окно живут в своих потоках. Если что-то не поднялось,
    # причина ложится в журнал строкой с приставкой «интерфейс:», а диктовка
    # работает дальше без этой части.
    def _interface(message: str) -> None:
        log_line(project_root, f"интерфейс: {message}")

    set_panel_logger(_interface)
    set_editor_logger(_interface)

    # Промпт создаётся сразу при запуске, а не при первом обращении: иначе
    # файл появляется только после первой диктовки с обработкой, и найти его
    # заранее нечем.
    load_prompt(project_root)

    if cfg.get("autostart") and not autostart.is_autostart_enabled():
        autostart.enable_autostart(project_root)

    stop_event = threading.Event()
    transcribe_cancel = threading.Event()
    restart_requested = False
    tray_app = None
    hotkey: HotkeyListener | None = None
    recorder = Recorder(
        min_duration_s=cfg["min_utterance_s"],
        device=cfg.get("microphone", ""),
    )
    store = RecordingStore(project_root)
    record_target_hwnd: int | None = None
    # Поток, который сейчас разбирает запись. Нужен, чтобы отличить честную
    # занятость от залипшего признака: если поток уже кончился, а флаг остался,
    # приложение навсегда перестаёт начинать запись.
    processing_thread: list[threading.Thread | None] = [None]

    def _set_processing_thread(thread: threading.Thread | None) -> None:
        processing_thread[0] = thread

    def _processing_thread_alive() -> bool:
        thread = processing_thread[0]
        return thread is not None and thread.is_alive()

    def request_restart() -> None:
        nonlocal restart_requested
        restart_requested = True
        stop_event.set()

    def reset_tray_idle() -> None:
        # Во время распознавания и обработки панель продолжает показывать ход
        # работы. Её окно раньше звали на экран заново на каждом шаге, и оно
        # мелькало. Поэтому «простой» ставится, только когда работы нет.
        if tray_app is not None and not busy.is_set():
            tray_app.set_activity("idle")

    def finish_recording_from_ui() -> None:
        if hotkey is not None:
            hotkey.reset_state()
        on_record_stop()

    def abort_transcription() -> None:
        transcribe_cancel.set()
        if hotkey is not None:
            hotkey.reset_state()
        if recorder.is_recording():
            if cfg.get("sound_feedback"):
                try:
                    quiet_beep_stop()
                except Exception:
                    pass
            recorder.stop()
            busy.clear()
            reset_tray_idle()
            return
        if tray_app is not None:
            tray_app.set_activity("transcribing", "остановка…")

    if use_tray:
        from dictation.tray import TrayApp

        tray_app = TrayApp(
            project_root=project_root,
            status_text="Диктовка: загрузка модели...",
            on_exit=stop_event.set,
            on_restart=request_restart,
            on_abort=abort_transcription,
            on_stop_recording=finish_recording_from_ui,
            on_microphone_change=recorder.set_device,
        )
        tray_app.start()

    print("Загрузка модели распознавания речи...")
    print(f"Потоки CPU в настройках: {cfg['cpu_threads']} (применяются при запуске)")
    log_line(project_root, "загрузка модели распознавания речи")
    # Распознавание одно и отложенное: сначала запись, потом текст. Движок
    # один — tinyasr. Если его нет, приложение не падает: запись в WAV
    # продолжает работать, а причина ложится в журнал и в трей.
    transcriber = Transcriber(
        cpu_threads=cfg["cpu_threads"],
        remove_fillers_enabled=cfg.get("remove_fillers", True),
        pause_newline_s=float(cfg.get("pause_newline_s", 2.0)),
        pause_paragraph_s=float(cfg.get("pause_paragraph_s", 6.0)),
    )
    runtime_label = transcriber.runtime_label()
    print(f"Модель загружена ({runtime_label})")
    log_line(project_root, f"модель загружена: {runtime_label}")
    log_line(
        project_root,
        f"движок распознавания: {runtime_label}"
        if transcriber.available
        else f"движок распознавания НЕ загружен: {transcriber.load_error}",
    )
    if tray_app is not None:
        tray_app.set_runtime_info(runtime_label)
        if not transcriber.available:
            tray_app.notify_engine_failed(transcriber.load_error or "движок не загружен")
    if use_tray:
        # Громкость видна на панели только во время записи.
        recorder.on_level = tray_app.set_microphone_level if tray_app is not None else None

    def _log_foreground(where: str) -> None:
        """Что на переднем плане перед вставкой: для журнала цепочки."""
        fg_hwnd, fg_title, fg_class = window_info(capture_foreground_window())
        log_line(
            project_root,
            f"{where}: на переднем плане hwnd={fg_hwnd}, «{fg_title}», класс={fg_class}",
        )

    # Решение об обработке на момент вопроса, а не на момент вставки. Кнопку
    # на панели можно нажать, пока идёт распознавание: ответ должен быть таким
    # же, как если бы её нажали до записи. Позже нажатие уже не переписывает
    # то, что решено: выключение посреди запроса к модели лишь отбрасывает её
    # ответ, а вставляется то, что распознали.
    def _ai_decision() -> bool:
        use_ai = cfg.get("ai_enabled", False)
        if tray_app is not None:
            use_ai = tray_app.ai_enabled()
        return use_ai

    def _ai_stopped(cancel: threading.Event) -> bool:
        """Пора ли бросить очередь абзацев: выключили ИИ или отменили.

        Спрашивается перед каждым запросом к модели: остаток очереди после
        выключения не уходит, а идущий запрос ждём не дольше его таймаута.
        """
        return cancel.is_set() or not _ai_decision()

    def on_record_start() -> bool:
        nonlocal record_target_hwnd, cfg
        if recorder.is_recording():
            # Уже пишем: второе нажатие не должно начинать заново и стирать
            # записанное. Пусть решает обработчик остановки.
            # В журнал — только когда горячая клавиша думает, что не пишет:
            # это значит, что состояния разошлись, и молчание тут скрывает
            # поломку целиком.
            if hotkey is not None and not hotkey.is_active():
                log_line(
                    project_root,
                    "нажатие при «записи» в микрофоне, о которой клавиша не знает: сбрасываю",
                )
                recorder.stop()
                busy.clear()
                return False
            return False
        if busy.is_set():
            if not _processing_thread_alive():
                # Признак занятости сам признаёт, что работы нет: поток
                # обработки кончился, а флаг остался. Такое уже случалось —
                # приложение «слушало» и молча ничего не делало, и лечилось
                # только перезапуском. Снимаем флаг и работаем дальше.
                message = "признак занятости залип, поток обработки уже завершился: снимаю"
                print(message)
                log_line(project_root, message)
                busy.clear()
                if hotkey is not None:
                    hotkey.reset_state()
                reset_tray_idle()
            else:
                log_line(project_root, "предыдущая диктовка ещё обрабатывается, запись не начата")
                return False
        # Настройки перечитываются перед каждой записью: ключ к сервису
        # обработки правят руками в файле, а приложение живёт без окна.
        # С загрузки прошли часы, и старое значение врало бы дальше.
        cfg = config.load_config()
        record_target_hwnd = capture_foreground_window()
        # Куда писать: номер, заголовок и класс окна. По этой строке видно,
        # то ли окно запомнили, и с чем потом сравнивается передний план.
        target_hwnd, target_title, target_class = window_info(record_target_hwnd)
        log_line(
            project_root,
            (
                f"целевое окно: hwnd={target_hwnd}, «{target_title}», "
                f"класс={target_class}"
            ),
        )
        busy.set()
        transcribe_cancel.clear()
        try:
            if cfg.get("sound_feedback"):
                try:
                    quiet_beep_start()
                except Exception:
                    pass
            print("Запись...")
            if tray_app is not None:
                tray_app.reset_session()
                tray_app.refresh_ai_settings()
                # Панель и звук — сперва, микрофон — сразу за ними: панель
                # должна показаться в момент нажатия, а не после открытия
                # микрофона, которое занимает время на старте.
                tray_app.set_activity("recording")
                # Громкость на момент нажатия: обработчик звука мерил её и до
                # этого, поэтому столбик сразу стоит по входу, а не на нуле.
                tray_app.set_microphone_level(recorder.current_level())
                # Сброс и первый рисунок — на экран здесь же: иначе панель
                # успевает показаться с картинкой прошлой диктовки — с
                # полосой под конец — и только потом её перерисовывает.
                tray_app.flush()
            if not recorder.start():
                # Запись уже идёт: второе нажатие не должно её стирать.
                # Показываем это человеку, чтобы не выглядело как зависание.
                message = "запись уже идёт, повторный запуск пропущен"
                print(message)
                log_line(project_root, message)
                busy.clear()
                if tray_app is not None:
                    tray_app.set_activity("recording")
                return False
            # Какое устройство открыто: при пропаже микрофона Windows берёт
            # другой, и он может молчать. Строка при записи экономит разбор:
            # по ней видно, слушали ли fifine или веб-камеру.
            device_name = recorder.input_device_name()
            log_line(
                project_root,
                f"запись начата: {device_name}" if device_name else "запись начата",
            )
            return True
        except BaseException as exc:
            # Любой выход, даже не «ошибка», обязан оставить приложение
            # готовым: иначе признак занятости переживёт сбой, и запись больше
            # не начнётся без перезапуска.
            busy.clear()
            reset_tray_idle()
            print(f"Ошибка записи: {exc}")
            log_line(project_root, f"ошибка записи: {type(exc).__name__}: {exc}")
            return False

    def process_audio(
        audio: np.ndarray,
        saved_path: Path | None = None,
        noise: np.ndarray | None = None,
    ) -> None:
        timer: TranscribeTimer | None = None
        progress_thread: threading.Thread | None = None
        stop_progress = threading.Event()
        # Был ли текст вставлен. По этому признаку в конце решается, о чём
        # честно писать в журнал, если запись осталась на диске.
        text_delivered = False

        def _progress_loop() -> None:
            while not stop_progress.wait(0.5):
                if timer is None or tray_app is None:
                    continue
                tray_app.set_activity(
                    "transcribing",
                    timer.detail(),
                    timer.progress(),
                )

        try:
            print("Распознаю...")
            audio_duration = len(audio) / SAMPLE_RATE
            estimate = estimate_transcribe_seconds(
                audio_duration,
                transcriber.device,
            )
            timer = TranscribeTimer(estimate)
            if tray_app is not None:
                tray_app.set_activity("transcribing", timer.detail(), 0.0)
                progress_thread = threading.Thread(
                    target=_progress_loop,
                    daemon=True,
                    name="transcribe-progress",
                )
                progress_thread.start()

            if transcribe_cancel.is_set():
                return

            def on_chunk(done: int, total: int) -> None:
                # На длинной записи это единственный признак движения: без
                # него видно только «Распознаю…» и решается, что всё встало.
                if tray_app is not None:
                    tray_app.set_activity(
                        "transcribing",
                        f"часть {done} из {total}",
                        done / total,
                    )

            log_line(project_root, f"распознаю {audio_duration:.1f} с")
            # Полная тишина — это когда в самой записи все нули. Спрашивать
            # про буфер записывающего нельзя: к этому времени остановка его
            # уже очистила (stop_with_noise), и проверка каждый раз отвечала
            # «тишина», хотя текст распознавался.
            if not np.any(audio):
                # Ни одного ненулевого отсчёта: дело не в модели и не в
                # громкости речи, а во входе. Называем это до распознавания,
                # чтобы причину не искать в модели и в тексте.
                log_line(
                    project_root,
                    (
                        f"вход отдал полную тишину за {audio_duration:.1f} с, "
                        f"микрофон «{recorder.input_device_name() or 'как в Windows'}»: "
                        "проверить, воткнут ли он и не выбран ли молчащий вход"
                    ),
                )
            if not transcriber.available:
                # Движка нет с самого старта: запись уже на диске, текст
                # взять неоткуда. Говорим причину прямо, а не «пустой текст»:
                # иначе её будут искать в микрофоне.
                reason = transcriber.load_error or "движок tinyasr не загружен"
                message = (
                    f"распознавание недоступно: {reason}; "
                    f"запись сохранена: {saved_path.name if saved_path else 'файл не сохранён'}"
                )
                print(message)
                log_line(project_root, message)
                if tray_app is not None:
                    tray_app.notify_engine_failed(reason)
                return
            try:
                text = transcriber.transcribe(audio, on_progress=on_chunk)
            except EngineError as exc:
                # Движок упал на этой записи. Запись остаётся в WAV, в трее —
                # причина: диктовка не должна теряться молча.
                message = (
                    f"движок tinyasr упал на записи: {exc}; "
                    f"запись сохранена: {saved_path.name if saved_path else 'файл не сохранён'}"
                )
                print(message)
                log_line(project_root, message)
                if tray_app is not None:
                    tray_app.notify_engine_failed(str(exc))
                return
            if transcribe_cancel.is_set():
                return

            if not text or not text.strip():
                print("Слишком короткая фраза, пропуск")
                # Громкость и микрофон рядом: по ним видно, молчал человек
                # или запись пришла пустой с другого входа.
                log_line(
                    project_root,
                    (
                        f"распознан пустой текст, запись оставлена: "
                        f"{saved_path.name if saved_path else 'файл не сохранён'}, "
                        f"громкость {peak_percent(audio)}% шкалы, "
                        f"микрофон «{recorder.input_device_name() or 'как в Windows'}»"
                    ),
                )
                return
            # Записи остаются на диске: папка «записи» нужна ещё и как собрание
            # своей речи. Текст кладём рядом, чтобы было понятно, что за звук.
            store.save_text(saved_path, text)
            store.keep(saved_path)
            saved_path = None

            # Распознавание закончено — гасим счётчик сразу. Его поток иначе
            # продолжает каждые полсекунды ставить статус «Распознаю…» и
            # затирает «Обрабатываю через ИИ…», пока ждём ответ модели.
            stop_progress.set()
            if progress_thread is not None:
                progress_thread.join(timeout=1.0)
                progress_thread = None
            use_ai = _ai_decision()
            if tray_app is not None and not (use_ai and not transcribe_cancel.is_set()):
                # Распознавание — единственная ступень: доводим её до конца.
                tray_app.mark_transcribed()
            raw_text = text
            ai_error: str | None = None
            # Кнопка панели и настройка говорят одно и то же: нажатие пишется
            # в config.json, поэтому `cfg` видит его уже в этом процессе.
            if use_ai and not transcribe_cancel.is_set():
                if tray_app is not None:
                    # Метка на панели говорит, что распознавание кончилось и
                    # началась вторая ступень: без неё две полосы не отличить.
                    tray_app.mark_transcribed()
                    tray_app.set_activity("processing", "жду ответа модели…")
                text, ai_error, use_ai = finish_ai(
                    text=text,
                    raw_text=raw_text,
                    project_root=project_root,
                    ai_enabled=_ai_decision,
                    should_stop=lambda: _ai_stopped(transcribe_cancel),
                    log=lambda message: log_line(project_root, message),
                    tray_app=tray_app,
                )
                if transcribe_cancel.is_set():
                    return

            auto_enter = cfg.get("paste_auto_enter", False)
            if tray_app is not None and tray_app.should_skip_auto_enter():
                auto_enter = False

            pasted, enter_sent = paste_text(
                text,
                append_space=cfg["paste_append_space"],
                auto_enter=auto_enter,
                target_hwnd=record_target_hwnd,
            )
            if tray_app is not None:
                tray_app.add_transcription(text)
                # Ошибка обработки остаётся на кнопке до следующей удачной:
                # уведомление гаснет само, а кнопка — нет.
                if ai_error is not None:
                    tray_app.report_ai_error(ai_error)
                elif use_ai:
                    tray_app.clear_ai_error()

            if pasted:
                suffix = " + Enter" if enter_sent else ""
                print(f"Вставлено{suffix}: {text}")
            else:
                print("Не удалось вставить текст")
                log_line(project_root, "не удалось вставить текст")
                if ai_error is None and text != raw_text:
                    print(f"Было распознано: {raw_text}")

            # В журнал — «вставлено» или «не удалось»: по одной строке видно,
            # дошёл ли распознанный текст до окна, и не приходится гадать,
            # потерялся он на вставке или его вовсе не было.
            log_line(
                project_root,
                f"{'вставлено' if pasted else 'НЕ вставлено'} ({len(text)} знаков)",
            )
            if pasted:
                text_delivered = True

            if timer is not None:
                record_speed_sample(
                    transcriber.device,
                    audio_duration,
                    timer.elapsed(),
                )
        finally:
            stop_progress.set()
            if progress_thread is not None:
                progress_thread.join(timeout=1.0)
            if hotkey is not None:
                hotkey.reset_state()
            # Файл дожил до этого места — значит, распознавание не довели до
            # текста. Говорим об этом прямо: иначе запись лежит в папке, а
            # человек считает её потерянной.
            #
            # Но бывает и наоборот: текст уже вставлен, а файл просто не
            # успели убрать — убрать не вышло. Тогда писать «не завершилось»
            # значит соврать о диктовке, которая прошла.
            if saved_path is not None and not text_delivered:
                message = f"распознавание не завершилось, запись сохранена: {saved_path.name}"
                print(message)
                log_line(project_root, message)
            busy.clear()
            reset_tray_idle()

    def _process_audio_guarded(
        audio: np.ndarray,
        saved_path: Path | None = None,
        noise: np.ndarray | None = None,
    ) -> None:
        """Распознать запись, что бы ни случилось.

        `busy` снимается в `finally` у `process_audio`, но туда ещё надо
        дойти: исключение до входа в `try` (например, при подсчёте длины или
        оценке времени) оставляло флаг взведённым навсегда. Тогда приложение
        больше не начинало ни одной записи — оно «слушало» и молчало, а
        вылечить это можно было только перезапуском. Поэтому здесь последний
        рубеж: любой сбой уходит в журнал, а флаг снимается всегда.
        """
        # Парные отметки «начал» и «закончил» с длительностью. Без второй
        # строки повисшая обработка неотличима от идущей: в журнале видно,
        # что работа началась, и больше ничего. По паре строк причина
        # видна глазами — где оборвалось и сколько шло.
        started = time.monotonic()
        log_line(project_root, "обработка начата")
        failure: str | None = None
        try:
            process_audio(audio, saved_path, noise)
        except BaseException as exc:  # noqa: BLE001 — приложение не должно замереть
            # Именно BaseException, а не Exception: выход из системы и прочие
            # «не ошибки» тоже проходят здесь, и оставлять после них признак
            # занятости взведённым нельзя. Раньше флаг переживал такой сбой, и
            # каждое следующее нажатие молча упиралось в «занято».
            failure = f"{type(exc).__name__}: {exc}"
            message = f"сбой обработки диктовки: {failure}"
            print(message)
            log_line(project_root, message)
        finally:
            busy.clear()
            _set_processing_thread(None)
            if hotkey is not None:
                hotkey.reset_state()
            reset_tray_idle()
            elapsed = time.monotonic() - started
            # Сбой уже записан строкой выше — повторять «закончил» за ним
            # незачем: выйдет две записи об одном событии.
            if failure is None:
                log_line(project_root, f"обработка закончена за {elapsed:.1f} с")
            else:
                log_line(project_root, f"обработка прервана через {elapsed:.1f} с")

    def on_record_stop() -> bool:
        if not recorder.is_recording():
            # Молчать здесь нельзя: снаружи это «нажимаю — ничего». Так уже
            # было 29 октября, когда микрофон отключился от USB: запись
            # считалась начатой, а остановка тихо выходила, и в журнале не
            # оставалось ни строки о поломке.
            log_line(project_root, "остановка: запись уже не идёт, останавливать нечего")
            return False
        stop_started = time.monotonic()
        if cfg.get("sound_feedback"):
            try:
                quiet_beep_stop()
            except Exception:
                pass
        # Звук забирается из кольца один раз: остановка закрывает вход, и всё
        # сказанное приходит сюда целиком. Распознавание — после этого, по
        # готовой записи.
        try:
            result = recorder.stop_with_noise()
        except Exception as exc:
            # Микрофон отвалился посреди записи — звук уже не вернуть, но
            # приложение обязано остаться живым. Без этого `busy` оставался
            # взведённым, и дальше ни одно нажатие не начинало запись:
            # снаружи это «включается, слушает и перестаёт работать».
            print(f"Ошибка остановки записи: {exc}")
            log_line(project_root, f"ошибка остановки записи: {exc}")
            busy.clear()
            reset_tray_idle()
            return False
        audio, noise = result if result is not None else (None, None)
        if audio is None:
            # Пусто: сказанного не хватило на минуту разборчивой записи.
            # Самая частая причина — микрофон отключился или выбран тот, что
            # молчит. Без строки в журнале это неотличимо от нормальной паузы.
            log_line(
                project_root,
                "запись пуста: микрофон ничего не собрал "
                "(отключён или выбран молчащий)",
            )
            busy.clear()
            reset_tray_idle()
            return True
        # Сначала на диск, потом распознавание. До этого шага запись жила
        # только в памяти, и любой сбой стирал её без следа.
        saved = store.save(audio, time.strftime("%Y-%m-%d_%H-%M-%S"))
        if saved is not None:
            # Длительность рядом с именем: по одной строке видно, сколько
            # человек говорил, и не надо открывать файл, чтобы это понять.
            log_line(
                project_root,
                f"запись сохранена: {saved.name} ({len(audio) / SAMPLE_RATE:.1f} с)",
            )
            store.trim()
        # Проверки на тишину нет нарочно. Она решала за человека, есть ли в
        # записи речь, и ошиблась: тихую диктовку («раз, два, три» на 8 %
        # шкалы) объявляла тишиной, хотя модель узнавала её. Теперь модель
        # слышит каждую запись, а когда текста нет — в журнале остаются
        # громкость записи и имя микрофона, чтобы причина была видна.
        # Звук уже на диске: дальше только распознать и вставить. В фоне,
        # чтобы клавиша отвечала сразу.
        worker = threading.Thread(
            target=_process_audio_guarded,
            args=(audio, saved, noise),
            daemon=True,
            name="process-audio",
        )
        _set_processing_thread(worker)
        worker.start()
        return True

    hotkey = HotkeyListener(
        hotkey=cfg["hotkey"],
        mode=cfg["hotkey_mode"],
        on_record_start=on_record_start,
        on_record_stop=on_record_stop,
    )

    def on_remote_toggle() -> None:
        if recorder.is_recording():
            on_record_stop()
            return
        if busy.is_set():
            return
        on_record_start()

    remote_trigger = UdpToggleServer(on_remote_toggle)

    hotkey_label = format_hotkey_label(cfg["hotkey"])

    def tray_status_text(mode: str) -> str:
        mode_hint = "удерживайте" if mode == "hold" else "нажмите"
        return f"Диктовка: {mode_hint} {hotkey_label}"

    def on_hotkey_mode_change(mode: str) -> None:
        cfg["hotkey_mode"] = mode
        hotkey.set_mode(mode)
        if tray_app is not None:
            tray_app.set_tooltip(tray_status_text(mode))

    mode_hint = "удерживайте" if cfg["hotkey_mode"] == "hold" else "нажмите"
    ready_msg = f"Готов. {mode_hint.capitalize()} {hotkey_label} для диктовки."
    if use_tray:
        tray_msg = tray_status_text(cfg["hotkey_mode"])
        if tray_app is not None:
            tray_app.set_hotkey_mode_handler(on_hotkey_mode_change)
            tray_app.set_hotkey_mode(cfg["hotkey_mode"])
            tray_app.set_tooltip(tray_msg)
        print(ready_msg)
    else:
        print(f"{ready_msg} Ctrl+C — выход.")

    hotkey.start()
    remote_trigger.start()
    if hotkey.is_listening():
        log_line(project_root, f"слушатель клавиш запущен: {cfg['hotkey']} ({cfg['hotkey_mode']})")
    else:
        # Слушатель клавиш может не подняться, если приложение с большими
        # правами перехватывает ввод. Без этой записи поломка выглядит как
        # «нажимаю — ничего», и связи с правами не видно.
        message = (
            "слушатель клавиш НЕ запустился: горячая клавиша не сработает. "
            "Причина обычно в другом приложении, запущенном от администратора, "
            "либо в перехвате ввода."
        )
        print(message)
        log_line(project_root, message)
        if tray_app is not None:
            tray_app.notify_hotkey_failed()
    try:
        while not stop_event.wait(timeout=0.5):
            pass
    except KeyboardInterrupt:
        print("\nВыход...")
    finally:
        remote_trigger.stop()
        hotkey.stop()
        recorder.close()
        if tray_app is not None:
            tray_app.stop()
        if restart_requested:
            from dictation.restart import relaunch

            # Работу новый экземпляр перечитать не может: он наследует её
            # оттого, кто его запустил. Поэтому после перезапуска из меню
            # приложение дозапускается само, а не ждёт следующего входа.
            relaunch(project_root, config.CONFIG_PATH, parent_pid=os.getpid())
        sys.exit(0)


if __name__ == "__main__":
    main()
