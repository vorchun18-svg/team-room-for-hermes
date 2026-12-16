"""Вложение по пути: кавычки, невидимые метки и file:// не должны давать «путь недоступен»."""
import os
import tempfile
import unittest

from server import attachments as a


class CleanPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.file = os.path.join(self.tmp.name, "Платформа — ТЗ v18.md")
        with open(self.file, "w", encoding="utf-8") as fh:
            fh.write("x")

    def tearDown(self):
        self.tmp.cleanup()

    def test_variants_are_accepted(self):
        p = self.file
        variants = [p, '"%s"' % p, "'%s'" % p, "\u00ab%s\u00bb" % p, "\u202a" + p,
                    "\u200e" + p + "\u200f", "  %s \n" % p, p + "\nsecond-line",
                    "file:///" + p.replace("\\", "/").replace(" ", "%20")]
        for v in variants:
            with self.subTest(v=v[:40]):
                self.assertEqual(a.check(v)["name"], os.path.basename(p))

    def test_missing_still_fails(self):
        with self.assertRaises(a.AttachmentError):
            a.check(os.path.join(self.tmp.name, "нет.md"))


if __name__ == "__main__":
    unittest.main()
