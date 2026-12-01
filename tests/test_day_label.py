import unittest
from datetime import date
from unittest.mock import patch

from tg import config
from tg.views import day_label


class DayLabelTest(unittest.TestCase):
    def test_today(self) -> None:
        with patch.object(config, "TODAY_LABEL", "Today"):
            self.assertEqual(day_label(date(2026, 11, 11), date(2026, 11, 11)), "Today")
        with patch.object(config, "TODAY_LABEL", "Hoy"):
            self.assertEqual(day_label(date(2026, 11, 11), date(2026, 11, 11)), "Hoy")

    def test_other_days_use_date_format(self) -> None:
        with patch.object(config, "DATE_FORMAT", "%d.%m.%Y"):
            self.assertEqual(
                day_label(date(2026, 11, 10), date(2026, 11, 11)), "10.11.2026"
            )
        with patch.object(config, "DATE_FORMAT", "%m/%d/%Y"):
            self.assertEqual(
                day_label(date(2025, 1, 2), date(2026, 11, 11)), "01/02/2025"
            )


if __name__ == "__main__":
    unittest.main()
