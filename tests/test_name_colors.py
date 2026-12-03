import unittest
from unittest.mock import MagicMock, patch

from tg import config
from tg.utils import get_color_by_str
from tg.views import name_color


def model(my_name: str) -> MagicMock:
    m = MagicMock()
    m.is_my_name.side_effect = lambda name: name == my_name
    return m


class NameColorTest(unittest.TestCase):
    def test_default_colors_by_name(self) -> None:
        m = model("Paul")
        self.assertEqual(name_color(m, "Paul"), get_color_by_str("Paul"))
        m.is_my_name.assert_not_called()

    def test_my_color_for_me_only(self) -> None:
        m = model("Paul")
        with patch.object(config, "MY_COLOR", 28):
            self.assertEqual(name_color(m, "Paul"), 28)
            self.assertEqual(name_color(m, "You", mine=True), 28)
            self.assertEqual(name_color(m, "Bob"), get_color_by_str("Bob"))


if __name__ == "__main__":
    unittest.main()
