"""Keep a self-rescheduling UI loop alive when one step fails.

A Tk loop that reschedules itself at the end of its callback dies on the
first uncaught exception: the window stays painted but nothing updates.
``StepGuard.run`` runs one step, catches failures and logs them with
throttling per error signature, so a new kind of error is always reported
once even after a long burst of another one.
"""
import sys
import traceback

MAX_SIGNATURES = 32
QUIT = object()


class StepGuard:
    def __init__(self, label='tiamos', stream=None):
        self.label = label
        self.stream = stream
        self.counts = {}   # (type, message) -> failures; bounded
        self.failures = 0  # consecutive failed steps

    def run(self, step):
        """The step's result, or None after a logged failure."""
        try:
            result = step()
        except Exception as error:  # noqa: BLE001 - the loop must survive any step error
            self.failures += 1
            self._log(error)
            return None
        self.failures = 0
        return result

    def _log(self, error):
        signature = (type(error).__name__, str(error)[:200])
        if signature not in self.counts and len(self.counts) >= MAX_SIGNATURES:
            self.counts.pop(next(iter(self.counts)))
        count = self.counts[signature] = self.counts.get(signature, 0) + 1
        if count in (1, 10, 100) or count % 1000 == 0:
            stream = self.stream or sys.stderr
            if stream is None:  # pythonw: no console
                return
            print(f'{self.label} error #{count}: {signature[0]}: {signature[1]}', file=stream, flush=True)
            traceback.print_exception(error, file=stream)
