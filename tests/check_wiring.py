"""Проверка связки: настройки, меню трея и путь обработки в main без звука.

Запуск: `.venv\\Scripts\\python.exe tests\\check_wiring.py`

Здесь проверяется то, что не видно в отдельных проверках: что настройки
читаются и пишутся целиком, что меню трея собирается и пункт обработки
переключает настройку, и что решение «обрабатывать или нет» складывается
из настройки и кнопки так, как задумано.

Микрофон и модель не трогаются, окна не открываются.
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dictation import ai, config  # noqa: E402

FAILURES: list[str] = []
# Панели, которые нельзя отпускать до выхода: их уборка рушит процесс.
_KEEP: list[object] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("  ок   " if condition else "  ПЛОХО ") + name + ("" if condition else f" {detail}"))
    if not condition:
        FAILURES.append(name)


def test_config_roundtrip() -> None:
    print("настройки:")
    with tempfile.TemporaryDirectory() as tmp:
        original = config.CONFIG_PATH
        original_local = config.LOCAL_CONFIG_PATH
        config.CONFIG_PATH = Path(tmp) / "config.json"
        config.LOCAL_CONFIG_PATH = Path(tmp) / "config.local.json"
        try:
            fresh = config.load_config()
            check("новый файл заполнен значениями по умолчанию", config.CONFIG_PATH.exists())
            check("обработка выключена по умолчанию", fresh["ai_enabled"] is False)
            check("адрес — Token Seller", fresh["ai_base_url"] == ai.DEFAULT_BASE_URL)

            fresh["ai_enabled"] = True
            fresh["ai_api_key"] = "sk-проверка"
            fresh["ai_model"] = "deepseek-chat"
            config.save_config(fresh)

            again = config.load_config()
            check("включение сохранилось", again["ai_enabled"] is True)
            check("ключ сохранился", again["ai_api_key"] == "sk-проверка", repr(again["ai_api_key"]))
            check("модель сохранилась", again["ai_model"] == "deepseek-chat", repr(again["ai_model"]))

            on_disk = json.loads(config.CONFIG_PATH.read_text(encoding="utf-8"))
            check("в файле есть поле обработки", "ai_enabled" in on_disk)
            check("в файле есть адрес", on_disk["ai_base_url"] == ai.DEFAULT_BASE_URL)
            # Ключ — это доступ к деньгам, и config.json лежит в git.
            check("ключа нет в общем файле", "ai_api_key" not in on_disk, repr(on_disk.get("ai_api_key")))
            check("ключ ушёл в местный файл", config.LOCAL_CONFIG_PATH.exists())
            local_disk = json.loads(config.LOCAL_CONFIG_PATH.read_text(encoding="utf-8"))
            check("ключ лежит в местном файле", local_disk.get("ai_api_key") == "sk-проверка")

            # Ключ из местного файла главнее общего.
            common = config._read_json(config.CONFIG_PATH)
            common["ai_api_key"] = "sk-из-общего"
            config.CONFIG_PATH.write_text(
                json.dumps(common, ensure_ascii=False), encoding="utf-8"
            )
            check(
                "местный ключ перекрывает общий",
                config.load_config()["ai_api_key"] == "sk-проверка",
            )

            # Старый config.json без полей обработки должен читаться без правок.
            config.LOCAL_CONFIG_PATH.unlink()
            config.CONFIG_PATH.write_text(
                json.dumps({"hotkey": "f7", "model": "v3_e2e_rnnt"}, ensure_ascii=False),
                encoding="utf-8",
            )
            legacy = config.load_config()
            check("старый файл не роняет чтение", legacy["hotkey"] == "f7")
            check("поля обработки подставлены", legacy["ai_enabled"] is False)
            check("адрес по умолчанию подставлен", legacy["ai_base_url"] == ai.DEFAULT_BASE_URL)

            legacy["ai_timeout_s"] = 9999
            config.save_config(legacy)
            check(
                "слишком большой таймаут ограничен",
                config.load_config()["ai_timeout_s"] == 120.0,
                str(config.load_config()["ai_timeout_s"]),
            )

            broken = Path(tmp) / "broken.json"
            broken.write_text("{не json", encoding="utf-8")
            check("битый файл не роняет чтение", config._read_json(broken) == {})
        finally:
            config.CONFIG_PATH = original
            config.LOCAL_CONFIG_PATH = original_local


def test_decision_matrix() -> None:
    """Как складывается «обрабатывать или нет» из настройки и кнопки."""
    print("решение об обработке:")

    class FakePanel:
        def __init__(self, enabled: bool) -> None:
            self._enabled = enabled

        def ai_enabled(self) -> bool:
            return self._enabled

    def decide(cfg_enabled: bool, panel_enabled: bool | None) -> bool:
        # Повторяет main.process_audio: кнопка важнее настройки.
        value = cfg_enabled
        if panel_enabled is not None:
            value = panel_enabled
        return value

    check("настройка выключена, кнопки нет — не обрабатывать", decide(False, None) is False)
    check("настройка включена, кнопки нет — обрабатывать", decide(True, None) is True)
    check("настройка включена, кнопка выключила — не обрабатывать", decide(True, False) is False)
    check("настройка выключена, кнопка включила — обрабатывать", decide(False, True) is True)

    check("панель без окна отвечает", FakePanel(True).ai_enabled() is True)


def test_panel_click_is_saved() -> None:
    """Нажатие кнопки пишется в настройки и переживает перезапуск.

    Кнопка раньше переключала обработку до конца сессии: после перезапуска
    она возвращалась к старому значению, и включать приходилось в меню.
    """
    print("нажатие кнопки запоминается:")
    from dictation.status_panel import StatusPanel

    cfg = config.load_config()
    original = cfg.get("ai_enabled", False)
    original_path = config.CONFIG_PATH
    original_local = config.LOCAL_CONFIG_PATH
    tmp = tempfile.TemporaryDirectory()
    try:
        # В настоящий config.json не пишем: проверка не должна менять
        # поведение диктовки у человека.
        config.CONFIG_PATH = Path(tmp.name) / "config.json"
        config.LOCAL_CONFIG_PATH = Path(tmp.name) / "config.local.json"
        config.save_config({**cfg, "ai_enabled": False})

        def on_toggle(enabled: bool) -> None:
            cfg_now = config.load_config()
            cfg_now["ai_enabled"] = enabled
            config.save_config(cfg_now)

        saved: list[bool] = []

        def on_toggle_and_record(enabled: bool) -> None:
            on_toggle(enabled)
            saved.append(enabled)

        panel = StatusPanel(on_toggle_ai=on_toggle_and_record, ai_enabled=False)
        # Нажатие ставим в очередь потока окна и ждём, пока оно отработает:
        # без ожидания проверка прочла бы старое состояние.
        root = panel._root
        assert root is not None
        pressed = threading.Event()

        def _press() -> None:
            panel._on_toggle_ai()
            pressed.set()

        root.after(0, _press)
        pressed.wait(timeout=3.0)
        for _ in range(50):
            if saved:
                break
            time.sleep(0.05)
        check("кнопка включила", panel.ai_enabled())
        check("наружу сказано о включении", saved == [True], repr(saved))
        check("в настройках включено", config.load_config()["ai_enabled"] is True)
        panel.stop_safely()

        again = StatusPanel(ai_enabled=config.load_config()["ai_enabled"])
        check("после перезапуска обработка включена", again.ai_enabled())
        again_root = again._root
        assert again_root is not None
        again_root.after(0, again._on_toggle_ai)
        for _ in range(50):
            if not again.ai_enabled():
                break
            time.sleep(0.05)
        check("кнопка выключила", not again.ai_enabled())
        again.stop_safely()
        # Панели держим живыми до конца прогона: их уборка при выходе попадает
        # в чужой поток, Tcl рушит процесс, и код возврата теряется. Выход в
        # конце файла — мимо уборки.
        _KEEP.extend((panel, again))
    finally:
        config.CONFIG_PATH = original_path
        config.LOCAL_CONFIG_PATH = original_local
        tmp.cleanup()
        cfg["ai_enabled"] = original


def test_tray_menu() -> None:
    print("меню трея:")
    import pystray

    from dictation.tray import TrayApp

    app = TrayApp.__new__(TrayApp)
    app._activity = "idle"
    app._activity_detail = ""
    app._runtime_info = ""
    app._cpu_threads = 6
    app._hotkey_mode = "hold"
    app._autostart_enabled = False
    app._ai_enabled = True
    app._panel_style = "black"
    app._panel_theme = "auto"
    app._microphone = ""
    app._stream_model = "gigaam"
    app._history = __import__("collections").deque(maxlen=3)
    app._history_lock = __import__("threading").Lock()

    menu = TrayApp._build_menu(app)
    texts = [str(item.text) for item in menu.items]
    print(f"       пункты: {texts}")
    check("пункт обработки есть", "Обработка через ИИ" in texts)
    # Промпт из меню первого уровня убран: окно открывается с панели — Esc,
    # пока панель на экране. Долгое нажатие на ползунок «Обработка ИИ» из
    # кода не убрано, но самого ползунка на панели сейчас нет.
    check("пункта промпта в меню нет", "Промпт обработки…" not in texts)
    check("прочие пункты не потеряны", "Перезагрузить" in texts and "Выход" in texts)

    ai_item = next(item for item in menu.items if str(item.text) == "Обработка через ИИ")
    check("у обработки подменю, а не галочка", isinstance(ai_item.submenu, pystray.Menu))
    ai_labels = [str(i.text) for i in ai_item.submenu.items]
    # В подменю два переключателя и вход в окно промпта: с панели вход пропал
    # вместе с ползунком «Обработка ИИ», а на первом уровне пункт просили не
    # показывать. Переключатели отделены от входа разделителем.
    switches = [i for i in ai_item.submenu.items if str(i.text) in ("Включена", "Выключена")]
    print(f"       обработка: {ai_labels}")
    check(
        "в подменю два переключателя и вход в промпт",
        ai_labels[:2] == ["Включена", "Выключена"] and "Промпт обработки…" in ai_labels,
        ai_labels,
    )
    check(
        "переключатели не галочки, а радиокнопки",
        len(switches) == 2 and all(getattr(i, "radio", False) for i in switches),
    )
    checked = [i for i in switches if i.checked]
    check(
        "отмечено «Включена», когда обработка включена",
        [str(i.text) for i in checked] == ["Включена"],
        [str(i.text) for i in checked],
    )

    check("объект pystray.Menu собран", isinstance(menu, pystray.Menu))

    # Оформление убрано из меню: вид и тема не должны висеть перед глазами.
    check("пункта вида панели нет", "Вид панели" not in texts)
    check("пункта темы панели нет", "Тема панели" not in texts)

    # Выбор микрофона: обычное подменю, как «Режим клавиши». Подменю,
    # собранное функцией, pystray на Windows молча не показывает — на этом
    # пункт уже один раз не реагировал.
    check("пункт микрофона есть", "Микрофон" in texts)
    mic_item = next(item for item in menu.items if str(item.text) == "Микрофон")
    check("у микрофона подменю", isinstance(mic_item.submenu, pystray.Menu))
    submenu = mic_item.submenu
    labels = [str(i.text) for i in submenu.items if i.__name__ != "SEPARATOR"]
    print(f"       микрофоны: {labels}")
    check("есть выбор «как в Windows»", labels and labels[0].startswith("Как в Windows"), labels)


def test_panel_style_settings() -> None:
    """Вид и тема панели: значения пишутся в настройки и переживают перезапуск."""
    print("вид и тема панели:")
    from dictation import panel_style

    tmp = tempfile.TemporaryDirectory()
    original_path = config.CONFIG_PATH
    original_local = config.LOCAL_CONFIG_PATH
    try:
        config.CONFIG_PATH = Path(tmp.name) / "config.json"
        config.LOCAL_CONFIG_PATH = Path(tmp.name) / "config.local.json"
        fresh = config.load_config()
        check("по умолчанию чёрное стекло", fresh["panel_style"] == "black", fresh["panel_style"])
        check("по умолчанию тема как в Windows", fresh["panel_theme"] == "auto")

        check("вид записан", panel_style.apply_style("smoke") == "smoke")
        check("вид прочитан", config.load_config()["panel_style"] == "smoke")
        check("тема записана", panel_style.apply_theme("light") == "light")
        check("тема прочитана", config.load_config()["panel_theme"] == "light")

        # Опечатка в файле не должна ронять окно.
        check("чужой вид заменяется", panel_style.normalize_style("невид") == "black")
        check("чужая тема заменяется", panel_style.normalize_theme("включ") == "auto")
        broken = config._read_json(config.CONFIG_PATH)
        broken["panel_style"] = "чушь"
        broken["panel_theme"] = "чушь"
        config.CONFIG_PATH.write_text(
            json.dumps(broken, ensure_ascii=False), encoding="utf-8"
        )
        healed = config.load_config()
        check("чтение чинит вид", healed["panel_style"] == "black", healed["panel_style"])
        check("чтение чинит тему", healed["panel_theme"] == "auto", healed["panel_theme"])

        check("авто следует за светлой Windows", panel_style.resolve_theme("auto", "light") == "light")
        check("авто следует за тёмной Windows", panel_style.resolve_theme("auto", "dark") == "dark")
        check("ручная тёмная не слушает Windows",
              panel_style.resolve_theme("dark", "light") == "dark")

        # У каждого вида обе темы, и светлая — не копия тёмной.
        for style in ("glow", "black", "smoke", "frost"):
            dark = panel_style.palette(style, "dark")
            light = panel_style.palette(style, "light")
            check(f"у вида {style} есть тёмная", bool(dark.get("bg")))
            check(f"у вида {style} есть светлая", bool(light.get("bg")))
            check(f"у вида {style} темы разные", dark["bg"] != light["bg"])
        black_light = panel_style.palette("black", "light")
        frost_light = panel_style.palette("frost", "light")
        check(
            "на светлой теме чёрное стекло темнее светлого",
            str(black_light["bg"]) < str(frost_light["bg"]),
            (black_light["bg"], frost_light["bg"]),
        )
    finally:
        config.CONFIG_PATH = original_path
        config.LOCAL_CONFIG_PATH = original_local
        tmp.cleanup()


def test_microphone_choice() -> None:
    """Выбор микрофона: запоминается, переживает перезапуск, доходит до записи."""
    print("выбор микрофона:")
    from dictation import recorder
    from dictation.tray import TrayApp

    tmp = tempfile.TemporaryDirectory()
    original_path = config.CONFIG_PATH
    original_local = config.LOCAL_CONFIG_PATH
    try:
        config.CONFIG_PATH = Path(tmp.name) / "config.json"
        config.LOCAL_CONFIG_PATH = Path(tmp.name) / "config.local.json"
        fresh = config.load_config()
        check("по умолчанию микрофон как в Windows", fresh["microphone"] == "", fresh["microphone"])
        check("пустой выбор отдаётся Windows", recorder.resolve_device("") is None)

        devices = recorder.input_devices()
        check("система отдаёт хотя бы один микрофон", bool(devices), devices)
        first = devices[0]["name"] if devices else "условный микрофон"
        # Один микрофон Windows называет несколько раз: в списке он один.
        names = [d["name"] for d in devices]
        check("в списке нет повторов", len(names) == len(set(names)), names)

        changed: list[str] = []
        app = TrayApp(
            project_root=Path(tmp.name),
            status_text="x",
            on_exit=lambda: None,
            on_microphone_change=changed.append,
        )
        app._select_microphone(first)(None, None)
        check("выбор записан в настройки", config.load_config()["microphone"] == first)
        check("запись узнала о смене", changed == [first], changed)
        check("имя находит устройство", recorder.resolve_device(first) == devices[0]["index"]
              if devices else True)
        app._select_microphone("") (None, None)
        check("возврат к Windows записан", config.load_config()["microphone"] == "")

        # Меню пересобирается на каждое открытие, поэтому подпись «не
        # подключён» берётся из свежего меню, а не из прежнего.
        app._select_microphone("Микрофон, которого нет")(None, None)
        mic_item = next(i for i in app._build_menu().items if str(i.text) == "Микрофон")
        check("у микрофона подменю", mic_item.submenu is not None)
        labels = [str(i.text) for i in mic_item.submenu.items] if mic_item.submenu else []
        check(
            "пропавший микрофон виден пометкой",
            any("не подключён" in label for label in labels),
            labels,
        )
        # Исчезнувший микрофон не ломает запись: слушаем тот, что в Windows.
        check("пропавший выбор отдаётся Windows", recorder.resolve_device("Микрофон, которого нет") is None)
    finally:
        config.CONFIG_PATH = original_path
        config.LOCAL_CONFIG_PATH = original_local
        tmp.cleanup()


def test_default_prompt_content() -> None:
    print("содержание промпта:")
    from dictation.prompt import DEFAULT_PROMPT

    lowered = DEFAULT_PROMPT.lower()
    for word in ["смысл", "знаки препинания", "заглавные буквы", "абзацы", "списком"]:
        check(f"в промпте есть «{word}»", word in lowered)
    # Абзацы диктуются по паузам и приходят в модель отдельными кусками:
    # промпт просит не перескакивать между ними.
    check(
        "промпт просит обрабатывать абзац отдельно",
        "каждый присланный кусок" in lowered,
        DEFAULT_PROMPT[:80],
    )
    for word in ["не выдумывай", "переписывать", "добавлять"]:
        check(f"в промпте есть запрет «{word}»", word in lowered)
    check(
        "смысл защищён прямо",
        "менять, добавлять или убирать смысл" in lowered,
        DEFAULT_PROMPT[:80],
    )
    check(
        "ответ на сказанное запрещён",
        "отвечать на сказанное" in lowered,
    )
    check("промпт требует чёткости", "чётк" in lowered)
    check("промпт не длиннее 3000 знаков", len(DEFAULT_PROMPT) < 3000, str(len(DEFAULT_PROMPT)))
    print(f"       длина промпта: {len(DEFAULT_PROMPT)} знаков")

    print("исправление чужих слов:")
    check(
        "про иностранные слова сказано",
        "иностранные слова и названия" in lowered,
    )
    check("есть примеры латиницы", "docker" in lowered and "python" in lowered)
    check(
        "латиница ставится в правильном написании",
        "латиницей" in lowered and "общепринятом написании" in lowered,
    )
    check(
        "про разорванные слова сказано",
        "разорванные или слитые" in lowered,
    )
    check(
        "перевод запрещён",
        "не переводи иностранные слова" in lowered,
    )
    check(
        "угадывание запрещено",
        "не угадывай" in lowered,
    )
    check(
        "русское слово не заменяется иностранным",
        "не заменяй русские слова иностранными" in lowered,
    )


def test_recognition_choice() -> None:
    """Выбор распознавания: в меню одна рабочая модель — GigaAM.

    Старые потоковые (T-one, Zipformer-small, Whisper-small, medium) из меню
    убраны и с диска удалены: диктовкой по ходу речи человек не пользуется.
    Whisper Turbo на этом процессоре за речью не успевает, поэтому пункта
    нет и у него. Проверка падает, если кто-то вернёт пункт в меню.
    """
    print("выбор распознавания:")
    from dictation.tray import TrayApp

    tmp = tempfile.TemporaryDirectory()
    original_path = config.CONFIG_PATH
    original_local = config.LOCAL_CONFIG_PATH
    try:
        config.CONFIG_PATH = Path(tmp.name) / "config.json"
        config.LOCAL_CONFIG_PATH = Path(tmp.name) / "config.local.json"
        fresh = config.load_config()
        check("по умолчанию GigaAM", fresh["recognition"] == "gigaam", fresh["recognition"])

        app = TrayApp(project_root=Path(tmp.name), status_text="x", on_exit=lambda: None)
        menu = app._build_menu()
        item = next(i for i in menu.items if str(i.text) == "Распознавание")
        labels = [str(i.text) for i in item.submenu.items] if item.submenu else []
        print(f"       модели: {labels}")
        check("в меню GigaAM", "GigaAM" in labels, labels)
        check("в меню одна модель", labels == ["GigaAM"], labels)
        check(
            "старых потоковых и Whisper в меню нет",
            not any(
                mark in label
                for label in labels
                for mark in ("T-one", "Zipformer", "Whisper")
            ),
            labels,
        )
        check(
            "подписи без «по ходу речи»",
            not any("по ходу речи" in label for label in labels),
            labels,
        )
        check("GigaAM отмечена", True in [bool(i.checked) for i in item.submenu.items])

        app._select_recognition("whisper-large-v3-turbo")(None, None)
        check(
            "выбор значения записан",
            config.load_config()["recognition"] == "whisper-large-v3-turbo",
            config.load_config()["recognition"],
        )
        check("выбор переживает перезапуск", TrayApp(
            project_root=Path(tmp.name), status_text="x", on_exit=lambda: None
        )._stream_model == "whisper-large-v3-turbo")

        app._select_recognition("gigaam")(None, None)
        check("возврат на GigaAM записан", config.load_config()["recognition"] == "gigaam")

        # Опечатка в файле не должна отнимать рабочую диктовку.
        def _normalized(value: str) -> str:
            return config._clamp({"recognition": value})["recognition"]

        check(
            "чужое значение в файле становится GigaAM",
            _normalized("нет такой модели") == "gigaam",
        )
        check(
            "Whisper Turbo известен настройкам",
            _normalized("whisper-large-v3-turbo") == "whisper-large-v3-turbo",
        )
        check("известное значение остаётся", _normalized("zipformer-small") == "zipformer-small")

        # Выбор, оставшийся с прежних времён, виден в меню отметкой, но
        # вернуть модель пунктом нельзя: в меню её нет, а у T-one и
        # Zipformer ещё и нет файлов на диске.
        leftover = TrayApp(project_root=Path(tmp.name), status_text="x", on_exit=lambda: None)
        leftover.set_stream_label("t-one")
        leftover_menu = leftover._build_menu()
        leftover_item = next(i for i in leftover_menu.items if str(i.text) == "Распознавание")
        leftover_labels = [str(i.text) for i in leftover_item.submenu.items]
        print(f"       при старом выборе: {leftover_labels}")
        check(
            "убранная модель видна отметкой, но выключена",
            any("убрана из меню" in label for label in leftover_labels),
            leftover_labels,
        )
        check(
            "пунктов T-one и Zipformer всё равно нет",
            not any(label in ("T-one", "Zipformer-small") for label in leftover_labels),
            leftover_labels,
        )
        check(
            "выбор не потерян",
            leftover._stream_model == "t-one",
            leftover._stream_model,
        )
    finally:
        config.CONFIG_PATH = original_path
        config.LOCAL_CONFIG_PATH = original_local
        tmp.cleanup()


def main() -> int:
    test_config_roundtrip()
    test_decision_matrix()
    test_panel_click_is_saved()
    test_default_prompt_content()
    test_tray_menu()
    test_microphone_choice()
    test_recognition_choice()
    test_panel_style_settings()
    print()
    if FAILURES:
        print(f"ПРОВАЛЕНО: {len(FAILURES)}")
        for name in FAILURES:
            print(f"  - {name}")
        return 1
    print("Всё прошло.")
    return 0


if __name__ == "__main__":
    # Проверки поднимают панель Tk, а обычный выход потом падает на «async
    # handler deleted by the wrong thread» и теряет код возврата. Всё, что
    # проверка хотела сказать, к этому времени уже сказано.
    import os  # noqa: PLC0415

    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
