import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from inv.cli import main


class Export(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = os.getcwd()
        os.chdir(self.dir)
        Path("items.json").write_text(json.dumps([
            {"sku": "B-2", "name": "Bolt", "qty": 40, "price": "0.25"},
            {"sku": "A-1", "name": "Anchor", "qty": 3, "price": "12"}]))

    def tearDown(self):
        os.chdir(self.old)

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(list(argv))
        return code, out.getvalue()

    def test_list(self):
        self.assertEqual(self.run_cli("list"), (0, "A-1\tAnchor\t3\t12.00\nB-2\tBolt\t40\t0.25\n"))

    def test_export_csv(self):
        self.assertEqual(self.run_cli("export", "--format", "csv"),
                         (0, "sku,name,qty,price\nA-1,Anchor,3,12.00\nB-2,Bolt,40,0.25\n"))
