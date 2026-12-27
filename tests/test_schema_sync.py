from __future__ import annotations

import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
SPEC = PROJECT.parent / "bot-spec" / "schema.sql"
RUNTIME = PROJECT / "bot" / "db" / "schema.sql"


class SchemaSyncTests(unittest.TestCase):
    def test_spec_and_runtime_schema_identical(self):
        """Схема в ТЗ и в коде не должны разъезжаться."""
        self.assertTrue(SPEC.exists(), f"нет файла ТЗ: {SPEC}")
        self.assertEqual(
            SPEC.read_text(encoding="utf-8"),
            RUNTIME.read_text(encoding="utf-8"),
            "bot-spec/schema.sql и bot/db/schema.sql разошлись — обновите оба",
        )
