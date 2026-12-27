from __future__ import annotations

import ast
import os
import re
import unittest
from pathlib import Path

from bot import texts
from bot.keyboards import common as kb

CYRILLIC = re.compile(r"[А-Яа-яЁё]")
BOT_DIR = Path(__file__).resolve().parent.parent / "bot"

# Файлы, где слов быть не должно: все фразы живут в texts.py.
# main.py сюда не входит: там только служебные строки логов и консоли.
SILENT_FILES = [
    BOT_DIR / "keyboards" / "common.py",
    BOT_DIR / "views.py",
    *sorted((BOT_DIR / "handlers").glob("*.py")),
]


def cyrillic_literals(path: Path) -> list[tuple[int, str]]:
    """Строковые литералы файла с русскими буквами (docstring-и не считаются)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        if id(node) in docstrings:
            continue
        if CYRILLIC.search(node.value):
            found.append((node.lineno, node.value))
    return found


class SingleSourceOfWordsTests(unittest.TestCase):
    """Все слова — в texts.py. Остальной код только подставляет их.

    Тест падает, если кто-то снова напишет фразу прямо в обработчике:
    тогда правка texts.py перестанет менять то, что видит клиент.
    """

    def test_only_texts_holds_words(self):
        offenders = {}
        for path in SILENT_FILES:
            places = cyrillic_literals(path)
            if places:
                offenders[str(path.relative_to(BOT_DIR))] = places
        self.assertEqual(offenders, {}, f"слова вне texts.py: {offenders}")

    def test_all_button_labels_live_in_texts(self):
        labels = [button.text for row in kb.main_menu().inline_keyboard for button in row]
        self.assertIn(texts.BTN_BOOK, labels)
        self.assertIn(texts.BTN_PRICE, labels)

    def test_price_button_text_comes_from_texts(self):
        """Регрессия: правка «Прайс и работы» в texts.py не меняла кнопку."""
        price_button = kb.main_menu().inline_keyboard[1][0]
        self.assertEqual(price_button.text, texts.BTN_PRICE)

    def test_no_unfilled_placeholders_in_simple_texts(self):
        """У простых констант не должно оставаться {} после правок."""
        simple = [
            texts.MY_BOOKINGS_EMPTY,
            texts.UNKNOWN,
            texts.NO_ACCESS,
            texts.SUBSCRIPTION_OFF,
            texts.MASTER_NO_COMMENT,
            texts.MIDWAY,
            texts.ALERT_CONFIRMED,
            texts.TITLE_CONFIRMED,
        ]
        for value in simple:
            self.assertNotIn("{", value, value)

    def test_button_labels_are_not_empty(self):
        """Случайно стёртая надпись кнопки оставила бы пустую кнопку в Telegram."""
        empty = [
            name
            for name in dir(texts)
            if name.startswith("BTN_") and not getattr(texts, name).strip()
        ]
        self.assertEqual(empty, [], f"пустые надписи кнопок: {empty}")


class PlaceholderSafetyTests(unittest.TestCase):
    """Имена подстановок в шаблонах: их нельзя переименовать незаметно."""

    def test_known_placeholders(self):
        # Приветствие — фиксированный текст без подстановок (адрес и список убраны)
        self.assertNotIn("{", texts.START)
        self.assertIn("{service}", texts.BOOKED)
        self.assertIn("{when}", texts.BOOKED)
        self.assertIn("{price}", texts.BOOKED)
        # CANCEL_RULE владелец может очистить ("" = правило скрыто) — проверяем только непустой
        if texts.CANCEL_RULE:
            self.assertIn("{cancel_hours}", texts.CANCEL_RULE)

    def test_greeting_has_no_address_or_feature_list(self):
        from bot.config import Config
        from bot.handlers import common

        cfg = Config(bot_token="t", master_tg_id=1, master_name="Мастер", master_address="Адрес")
        text = common.start_text(cfg, 12)
        self.assertEqual(text, texts.START)
        self.assertNotIn("Адрес", text)
        self.assertNotIn("Записаться", text)
        self.assertIn("Привет, Красотка", text)

    def test_cancel_rule_can_be_removed(self):
        """Пустая CANCEL_RULE отключает строку про отмену в меню."""
        from bot.config import Config
        from bot.handlers import common

        cfg = Config(bot_token="t", master_tg_id=1, master_name="Мастер", master_address="Адрес")
        original = texts.CANCEL_RULE
        try:
            texts.CANCEL_RULE = "Отмена бесплатно не позже чем за {cancel_hours} ч до визита."
            self.assertIn("Отмена бесплатно", common.menu_text(cfg, 12))
            # в приветствии правила быть не должно в любом случае
            self.assertNotIn("Отмена бесплатно", common.start_text(cfg, 12))

            texts.CANCEL_RULE = ""
            self.assertNotIn("Отмена бесплатно", common.menu_text(cfg, 12))
        finally:
            texts.CANCEL_RULE = original

    def test_menu_text_keeps_owner_edits(self):
        """Меню собирается из texts.MENU; адрес владелец может убрать сам."""
        from bot.config import Config
        from bot.handlers import common

        cfg = Config(bot_token="t", master_tg_id=1, master_name="Мастер", master_address="Адрес")
        text = common.menu_text(cfg, 12)
        self.assertIn("Меню", text)
        self.assertTrue(text.startswith(texts.MENU[:10]))
        self.assertFalse(text.rstrip().endswith("\n"))


class TextsWatcherTests(unittest.TestCase):
    """Правка texts.py подхватывается на ходу, без перезапуска."""

    def setUp(self):
        import shutil
        import sys

        self.root = Path(".test-tmp") / "watchpkg"
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "__init__.py").write_text("", encoding="utf-8")
        self.path = self.root / "sample.py"
        self.path.write_text('HELLO = "старый"\n', encoding="utf-8")

        sys.path.insert(0, str(self.root.parent.resolve()))
        self.addCleanup(sys.path.remove, str(self.root.parent.resolve()))
        self.addCleanup(sys.modules.pop, "watchpkg.sample", None)
        self.addCleanup(sys.modules.pop, "watchpkg", None)

    def _load(self):
        import importlib

        return importlib.import_module("watchpkg.sample")

    def test_reloads_after_edit(self):
        from bot.texts_watch import TextsWatcher

        module = self._load()
        watcher = TextsWatcher(module, self.path)
        self.assertFalse(watcher.reload_if_changed(), "без правки перечитывать нечего")

        self.path.write_text('HELLO = "новый"\n', encoding="utf-8")
        os.utime(self.path, (watcher._mtime + 10, watcher._mtime + 10))

        self.assertTrue(watcher.reload_if_changed())
        self.assertEqual(module.HELLO, "новый")
        self.assertFalse(watcher.reload_if_changed(), "повторно без правки — не перечитываем")

    def test_broken_file_keeps_working_copy(self):
        """Синтаксическая ошибка не должна ронять бота — работает прежний текст."""
        from bot.texts_watch import TextsWatcher

        module = self._load()
        watcher = TextsWatcher(module, self.path)
        self.path.write_text("HELLO = \n", encoding="utf-8")
        os.utime(self.path, (watcher._mtime + 10, watcher._mtime + 10))

        self.assertFalse(watcher.reload_if_changed())
        self.assertEqual(module.HELLO, "старый")
