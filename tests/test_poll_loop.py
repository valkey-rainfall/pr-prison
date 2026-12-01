"""The poll loop: cadence, a delta state before each full snapshot, and
stopping on SIGINT or SIGTERM with a session log."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_poller import ASSIGN, Clock, m, make, raw_pr, seed

from pr_prison import cli
from pr_prison.sessions import load_history

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent


@pytest.mark.parametrize("started, now, sleep", [
    (0, 2, 58),       # fast poll: the rest of the interval
    (0, 57, 5),       # never less than MIN_SLEEP_S
    (0, 100, 5),      # slow poll (full snapshot): the next one starts soon
])
def test_next_sleep_keeps_polls_an_interval_apart(started, now, sleep):
    assert cli.next_sleep(started, now, 60) == sleep


def test_defer_full_skips_a_timed_snapshot_but_never_the_first(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    assert c.snapshot_due(clock())
    first = c.poll(defer_full=True)              # no open PR list yet: the snapshot runs
    assert first["last_full_snapshot"] == first["generated_at"]
    assert not c.snapshot_due(clock())
    clock.t = m(76)                              # 16 minutes later: a snapshot is due
    assert c.snapshot_due(clock())
    deferred = c.poll(defer_full=True)
    assert deferred["last_full_snapshot"] == first["last_full_snapshot"]
    full = c.poll()
    assert full["last_full_snapshot"] == full["generated_at"]


def test_poll_cycle_writes_a_delta_state_before_the_full_snapshot(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    out = tmp_path / "state.json"
    past = load_history(tmp_path / "sessions")
    last = cli._poll_cycle(c, past, str(out), None)
    assert last["last_full_snapshot"] == last["generated_at"]

    clock.t = m(76)
    gql.updated[3] = raw_pr(3, reviews=[("reviewer-z", "CHANGES_REQUESTED", 75)])
    seen = []
    real_snapshot = c.snapshot

    def snapshot(now):
        on_disk = json.loads(out.read_text())   # what the screen shows while the full pass runs
        seen.append((on_disk["data_as_of"], {e["number"] for e in on_disk["feed"]}))
        real_snapshot(now)

    c.snapshot = snapshot
    final = cli._poll_cycle(c, past, str(out), last)
    assert seen == [(final["generated_at"], {1, 2, 3})]   # the review was on screen first
    assert final["last_full_snapshot"] == final["generated_at"]
    assert json.loads(out.read_text())["last_full_snapshot"] == final["generated_at"]


def test_poll_cycle_runs_one_poll_when_no_snapshot_is_due(tmp_path):
    clock = Clock(m(60))
    gql, rest, c = make(tmp_path, clock, ASSIGN)
    seed(gql)
    past = load_history(tmp_path / "sessions")
    last = cli._poll_cycle(c, past, str(tmp_path / "state.json"), None)
    clock.t = m(61)
    calls = []
    real_poll = c.poll
    c.poll = lambda **kw: (calls.append(kw), real_poll(**kw))[1]
    cli._poll_cycle(c, past, str(tmp_path / "state.json"), last)
    assert calls == [{"defer_full": False}]


def test_poll_loop_keeps_cadence_and_logs_the_session_on_interrupt(tmp_path, capsys):
    gql, rest, c = make(tmp_path, Clock(m(60)), ASSIGN)
    seed(gql)
    ticks = iter([0.0, 3.0, 60.0, 61.0])
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    before = {sig: signal.getsignal(sig) for sig in cli.STOP_SIGNALS}
    assert cli._poll_loop(c, c.cfg, str(tmp_path / "state.json"), clock=lambda: next(ticks),
                          sleep=fake_sleep) == 0
    assert sleeps == [57.0, 59.0]
    assert json.loads((tmp_path / "sessions" / "session-1.json").read_text())["session"] == 1
    assert "session #1 logged" in capsys.readouterr().err
    assert {sig: signal.getsignal(sig) for sig in cli.STOP_SIGNALS} == before


def test_stop_handler_raises_keyboard_interrupt():
    with pytest.raises(KeyboardInterrupt):
        cli._stop_polling(signal.SIGTERM, None)


CHILD = """
import sys
sys.path[:0] = [{tests!r}, {root!r}]
from test_poller import ASSIGN, Clock, m, make, seed
from pr_prison import cli
from pathlib import Path
tmp = Path({tmp!r})
gql, rest, c = make(tmp, Clock(m(60)), ASSIGN)
seed(gql)
sys.exit(cli._poll_loop(c, c.cfg, str(tmp / "state.json")))
"""


def _ignore_sigint():
    # What a shell does for a background job (`pr-prison poll &`).
    signal.signal(signal.SIGINT, signal.SIG_IGN)


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_background_poller_stops_on_signal_and_writes_the_session_log(tmp_path, sig):
    script = tmp_path / "child.py"
    script.write_text(CHILD.format(tests=str(TESTS), root=str(ROOT), tmp=str(tmp_path)))
    proc = subprocess.Popen([sys.executable, str(script)], cwd=str(tmp_path), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, preexec_fn=_ignore_sigint,
                            start_new_session=True)
    try:
        deadline = time.monotonic() + 30
        while not (tmp_path / "state.json").exists():
            assert proc.poll() is None, proc.communicate()
            assert time.monotonic() < deadline, "child wrote no state.json"
            time.sleep(0.05)
        proc.send_signal(sig)
        _, err = proc.communicate(timeout=30)
        assert proc.returncode == 0, err
        log = json.loads((tmp_path / "sessions" / "session-1.json").read_text())
        assert log["session"] == 1 and "session #1 logged" in err
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
