import io
import unittest

from loop_guard import MAX_SIGNATURES, QUIT, StepGuard


class StepGuardTests(unittest.TestCase):
    def guard(self):
        self.out = io.StringIO()
        return StepGuard('test', stream=self.out)

    def test_a_failing_step_returns_none_and_the_loop_can_go_on(self):
        guard = self.guard()
        self.assertIsNone(guard.run(lambda: 1 / 0))
        self.assertEqual(guard.failures, 1)
        self.assertIn('ZeroDivisionError', self.out.getvalue())
        self.assertIs(guard.run(lambda: QUIT), QUIT, 'Only the quit result stops the loop')
        self.assertEqual(guard.failures, 0)

    def test_logging_is_throttled_per_signature(self):
        guard = self.guard()
        for _ in range(150):
            guard.run(lambda: {}['missing'])
        self.assertEqual(self.out.getvalue().count('test error #'), 3, 'Failures 1, 10 and 100')
        guard.run(lambda: int('x'))
        self.assertIn('ValueError', self.out.getvalue(), 'A new kind of error is reported at once')

    def test_signatures_are_bounded(self):
        guard = self.guard()
        for index in range(MAX_SIGNATURES * 3):
            guard.run(lambda index=index: (_ for _ in ()).throw(RuntimeError(str(index))))
        self.assertLessEqual(len(guard.counts), MAX_SIGNATURES)

    def test_no_console_is_safe(self):
        guard = StepGuard('test')
        import sys
        saved, sys.stderr = sys.stderr, None
        try:
            self.assertIsNone(guard.run(lambda: 1 / 0))
        finally:
            sys.stderr = saved


if __name__ == '__main__':
    unittest.main()
