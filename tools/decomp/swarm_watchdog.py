#!/usr/bin/env python3
"""Watchdog for the decomp swarm (tools/decomp/swarm.py).

Each pass: for every running slot in build/swarm/<run>/state.json, restart
the worker (same pi session-id, prompt = resume) if its pid is dead without
a terminal RESULT.md, or if heartbeat+log have been silent longer than the
run's stall_minutes. Restart budget: max_restarts per function, then the
slot is marked failed. State mutations hold the run's flock, so this is
safe to run alongside the orchestrator (which runs the same watchdog pass
in its own loop); prefer one or the other, not both polling hot.

  swarm_watchdog.py                 # one pass on the newest run
  swarm_watchdog.py --run-id <id> --loop --interval 60
"""
import argparse, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import swarm  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run-id")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--interval", type=int, default=60)
    a = ap.parse_args()
    base = swarm.ROOT / "build/swarm"
    run_dir = base / a.run_id if a.run_id else sorted(base.glob("*"))[-1]
    while True:
        with swarm.Lock(run_dir):
            st = swarm.load_state(run_dir)
            done = swarm.watchdog_once(run_dir, st)
            for s in done:
                swarm.log(run_dir, f"watchdog: slot {s['id']} {s['fn']} -> {s['state']} (orchestrator will harvest)")
            swarm.save_state(run_dir, st)
        if not a.loop:
            return
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
