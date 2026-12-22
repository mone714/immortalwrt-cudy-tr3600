"""Run the tests of a module in several processes, as most of their time goes into starting programs.

A module that has "load_tests = parallel.load_tests" uses it; the command stays python3 -m unittest.
Naming a class or a test runs it in this process as usual, and so do fixtures of a class or a module.
"""
import atexit
import io
import multiprocessing
import os
import sys
import tempfile
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path


class Programs:
    """Fake programs that all tests share, in all processes: macOS takes long to start one for the first time."""

    def __init__(self, name):
        variable = 'TEST_PROGRAMS_' + name
        if variable not in os.environ:
            folder = tempfile.TemporaryDirectory()
            atexit.register(folder.cleanup)
            os.environ[variable] = folder.name
        self.folder = Path(os.environ[variable])

    def put(self, name, text):
        """The path of the program with this name and text, made if there is none yet."""
        path = self.folder / name
        if not path.exists():
            # In one step, as another process may look for it.
            new = path.with_name(f'{name}.{os.getpid()}')
            new.write_text(text, encoding='utf-8')
            new.chmod(0o755)
            new.replace(path)
        return path


def flat(tests):
    for test in tests:
        if isinstance(test, unittest.TestSuite):
            yield from flat(test)
        else:
            yield test


def run(kind, name):
    """In a worker: run one test. Its outcomes as (method of the result, text), and its duration."""
    result = unittest.TextTestResult(unittest.runner._WritelnDecorator(io.StringIO()), False, 0)
    test = kind(name)
    test.run(result)
    outcomes = [('addFailure', f'{case}\n{text}') for case, text in result.failures]
    outcomes += [('addError', f'{case}\n{text}') for case, text in result.errors]
    outcomes += [('addSkip', reason) for _, reason in result.skipped]
    outcomes += [('addExpectedFailure', text) for _, text in result.expectedFailures]
    outcomes += [('addUnexpectedSuccess', '') for _ in result.unexpectedSuccesses]
    if kind._class_cleanups:
        # Nobody would call it, as a worker has no end of the class.
        outcomes.append(('addError', f'{test}\naddClassCleanup in a test needs a class with setUpClass'))
    return outcomes, sum(seconds for _, seconds in getattr(result, 'collectedDurations', []))


def together(kind):
    """Has this class something to do before or after all of its tests? A worker only knows single ones."""
    module = sys.modules[kind.__module__]
    return (any(getattr(kind, name).__func__ is not getattr(unittest.TestCase, name).__func__ for name in ('setUpClass', 'tearDownClass'))
            or bool(kind._class_cleanups) or hasattr(module, 'setUpModule') or hasattr(module, 'tearDownModule'))


class WorkerFailure(Exception):
    """What went wrong in a worker, with its traceback as the text."""


class Suite(unittest.TestSuite):
    def run(self, result, debug=False):
        tests, here = [], []
        for test in flat(self):
            (here if together(type(test)) else tests).append(test)
        workers = min(os.cpu_count() or 1, 8, len(tests))
        # A test that could not be loaded is no method of a class that a worker can import.
        if debug or workers < 2 or any(type(test).__module__.startswith('unittest') for test in tests + here):
            return super().run(result, debug)
        with ProcessPoolExecutor(workers, multiprocessing.get_context('spawn')) as pool:
            waiting = [(test, pool.submit(run, type(test), test._testMethodName)) for test in tests]
            for test, future in waiting:
                if result.shouldStop:
                    future.cancel()
                    continue
                result.startTest(test)
                try:
                    outcomes, seconds = future.result()
                except Exception as problem:
                    outcomes, seconds = [('addError', repr(problem))], 0
                for method, text in outcomes:
                    if method == 'addUnexpectedSuccess':
                        result.addUnexpectedSuccess(test)
                    else:
                        getattr(result, method)(test, text if method == 'addSkip' else (WorkerFailure, WorkerFailure(text), None))
                if not outcomes:
                    result.addSuccess(test)
                if hasattr(result, 'addDuration'):
                    result.addDuration(test, seconds)
                result.stopTest(test)
        return unittest.TestSuite(here).run(result)


def load_tests(loader, tests, pattern):
    return Suite(tests)
