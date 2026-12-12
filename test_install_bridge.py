from pathlib import Path
import unittest

from install_bridge import EMPTY, transform


class Registration(unittest.TestCase):
    def test_preserves_settings_and_removes_only_own_entry(self):
        module = Path(r"C:\Test 1\MailTrash.tbp")
        data = b"[Other]\r\nCount=3\r\n\r\n" + EMPTY + b"\r\n"
        changed = transform(data, module)
        self.assertIn(b"Bat64Plugin #1=C:\\Test 1\\MailTrash.tbp\r\n", changed)
        self.assertEqual(transform(changed, module, remove=True), data)
        with self.assertRaises(RuntimeError):
            transform(changed, module)
        with self.assertRaises(RuntimeError):
            transform(changed, Path("other.tbp"), remove=True)

    def test_foreign_or_ambiguous_config_stops(self):
        for data in (EMPTY*2, b"", EMPTY + b"Bat64Plugin #2=other.tbp\r\n",
                     EMPTY.replace(b"=0", b"=1"), EMPTY + b"Other=1\r\n"):
            with self.assertRaises(RuntimeError):
                transform(data, Path("module.tbp"))
