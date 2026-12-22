import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SAMPLE = '''
import os
import unittest
import parallel

load_tests = parallel.load_tests


class Plain(unittest.TestCase):
    def test_passes(self): self.assertNotEqual(os.getpid(), int(os.environ['MAIN']))
    def test_fails(self): self.fail('wrong')
    def test_skips(self): self.skipTest('no')
    @unittest.expectedFailure
    def test_known(self): self.fail('known')
    @unittest.expectedFailure
    def test_mended(self): pass


class Late(unittest.TestCase):
    def test_late(self): self.addClassCleanup(print)


class Fixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ready = True
        cls.addClassCleanup(print, 'cleaned up')

    @classmethod
    def tearDownClass(cls): print('torn down')
    def test_ready(self): self.assertTrue(self.ready)
    def test_still_ready(self): self.assertTrue(self.ready)
'''


@unittest.skipIf((os.cpu_count() or 1) < 2, 'nothing is parallel with one processor')
class ParallelTest(unittest.TestCase):
    def test_outcomes_and_fixtures(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'sample.py').write_text(SAMPLE, encoding='utf-8')
            code = "import os, unittest; os.environ['MAIN'] = str(os.getpid()); unittest.main('sample', argv=['sample', '-v'])"
            result = subprocess.run([sys.executable, '-c', code], cwd=folder, env={**os.environ, 'PYTHONPATH': str(HERE)},
                                    capture_output=True, encoding='utf-8', timeout=60)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, 'torn down\ncleaned up\n')
        self.assertIn('Ran 8 tests', result.stderr)
        self.assertIn('FAILED (failures=1, errors=1, skipped=1, expected failures=1, unexpected successes=1)', result.stderr)
        self.assertEqual(sorted(re.findall(r'^(?:FAIL|ERROR): (\w+)', result.stderr, re.M)), ['test_fails', 'test_late'])
        self.assertIn('needs a class with setUpClass', result.stderr)


if __name__ == '__main__':
    unittest.main()
