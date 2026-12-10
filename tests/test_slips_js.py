"""Pick'em slip generator and fantasy-score math (arbwatch/web/slips.js), run with node.
Skipped when node isn't installed; the board itself needs no node."""
from pathlib import Path
import shutil
import subprocess
import unittest

NODE = shutil.which('node')


@unittest.skipUnless(NODE, 'node is not installed')
class SlipsJS(unittest.TestCase):
    def test_slips_math(self):
        script = Path(__file__).parent / 'js' / 'slips_test.js'
        run = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == '__main__':
    unittest.main()
