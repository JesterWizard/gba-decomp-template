#!/usr/bin/env python3
"""Swarm orchestrator: 10 pi sub-agents, 1 unmatched function each.

Workers run headless `pi -p` in isolated git worktrees off origin/master and
may write only build/swarm-round/<fn>/ (best.c + RESULT.md) -- see
docs/lessons/worker-playbook.md. This orchestrator is the only writer
to tracked files, in its own integration worktree:

  worker claims MATCH -> re-verify with match_function.py -> integrate_c.py
  -> `make compare` -> Windows toast (tools/notify_done.sh) -> README ledger
  -> every 10 matches: commit, push, `gh pr create` + squash-merge into the
  base branch (master; this repo has no `main`), toast again, refill.

Watchdog (same loop, also runnable standalone via swarm_watchdog.py):
a worker whose heartbeat/log is stale > --stall-minutes, or that exits
without a terminal RESULT.md, is killed (process group) and restarted on the
same pi session-id, up to --max-restarts per function.

State/log/heartbeats: build/swarm/<run-id>/   (gitignored, like build/)
Usage:
  swarm.py run [--agents 10] [--stall-minutes 25]
  swarm.py status [--run-dir build/swarm/<id>]
"""
import argparse, fcntl, json, os, shutil, signal, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = "master"  # origin/HEAD; this repo has no `main` branch
ROUND = "swarm-round"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(run_dir, msg):
    line = f"[{now()}] {msg}"
    print(line, flush=True)
    with open(run_dir / "events.log", "a") as f:
        f.write(line + "\n")


def notify(title, msg):
    """Windows toast via the repo notifier (PowerShell on WSL2)."""
    try:
        subprocess.run([str(ROOT / "tools/notify_done.sh"), title, msg],
                       timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:  # notifications must never kill the swarm
        print(f"notify failed: {e}", flush=True)


def run(cmd, cwd=None, timeout=None, check=False):
    return subprocess.run(cmd, cwd=cwd, timeout=timeout, check=check,
                          text=True, capture_output=True)


def save_state(run_dir, st):
    tmp = run_dir / "state.json.tmp"
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(run_dir / "state.json")


def load_state(run_dir):
    return json.loads((run_dir / "state.json").read_text())


class Lock:
    def __init__(self, run_dir):
        self.fd = open(run_dir / "state.lock", "w")

    def __enter__(self):
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.fd, fcntl.LOCK_UN)


def pick_functions(n, exclude, cwd):
    """Next unmatched functions: next_queue recommended/backlog, minus parked
    proven-exhaustion WIP and anything already attempted this run."""
    out = run([sys.executable, "tools/decomp/next_queue.py", "--json", "-n", "500"], cwd=cwd)
    d = json.loads(out.stdout)
    wip = {w["name"] for w in d.get("wip", [])}
    seen, picks = set(exclude), []
    for row in d.get("recommended", []) + d.get("backlog", []):
        name = row["name"]
        if name in seen or name in wip or row.get("blocked"):
            continue
        seen.add(name)
        picks.append(name)
        if len(picks) >= n:
            break
    return picks


def make_worktree(run_dir, dest, ref="origin/master"):
    if (dest / ".git").exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = run(["git", "worktree", "add", "--detach", str(dest), ref], cwd=ROOT)
    if r.returncode:
        raise RuntimeError(f"worktree add failed: {r.stderr}")
    # gitignored local assets a fresh checkout lacks (symlink, never copy ROM)
    for rel in ("baserom.gba", "tools/agbcc", "tools/decomp-permuter", "tools/luvdis"):
        link, target = dest / rel, ROOT / rel
        if target.exists() and not link.exists():
            link.symlink_to(target, target_is_directory=target.is_dir())
    return dest


PROMPT = """\
You are ONE swarm worker in a byte-matching GBA decompilation swarm.
You own exactly ONE function: {fn}
Read docs/lessons/worker-playbook.md and follow it, with these overrides:
- Work ONLY inside {workdir} (your isolated worktree). Write ONLY under
  build/{round}/{fn}/ there. No tracked-file edits, no git, no make,
  no integrate_c.py, no park_wip.py, no permuter/auto.py.
- Tools: python3 tools/decomp/agent_packet.py {fn} ; python3 tools/decomp/family.py {fn};
  python3 tools/decomp/match_function.py {fn} <your.c> ; test_variants.py/mutate.py/sweep_seeds.py for sweeps.
- HEARTBEAT: run `touch {heartbeat}` at least every tool batch. The watchdog
  kills and restarts you if it goes stale ({stall} min).
- Stop ONLY on: (a) match_function.py prints MATCH -> save that C as
  build/{round}/{fn}/best.c and write RESULT.md whose first line is
  "MATCH {fn}" plus what made it match; or (b) proven exhaustion per the
  brief -> RESULT.md first line "EXHAUSTED {fn}" with residual diff, deciding
  compiler pass, variants scored, and why the rest is unreachable.
- Never ask the user, never stop at a deadline, never guess: measure first.
End with a one-line summary. The orchestrator re-verifies and integrates;
you do not.
"""

RESTART_PROMPT = """\
Continue your swarm assignment for {fn} in this worktree. Your previous run
was restarted by the watchdog (stall or exit). Run: touch {heartbeat}
Read build/{round}/{fn}/RESULT.md and best.c if present, keep every lever
already tried, and resume: match (best.c + RESULT.md first line "MATCH {fn}")
or proven exhaustion (RESULT.md first line "EXHAUSTED {fn}"). Write only
under build/{round}/{fn}/. Measure, do not guess.
"""


def launch_worker(run_dir, slot, st, restart=False):
    fn, wt = slot["fn"], Path(slot["worktree"])
    slot_dir = run_dir / "slots" / f"{slot['id']}-{fn}"
    slot_dir.mkdir(parents=True, exist_ok=True)
    heartbeat = slot_dir / "heartbeat"
    heartbeat.touch()
    prompt = (RESTART_PROMPT if restart else PROMPT).format(
        fn=fn, workdir=wt, round=ROUND, heartbeat=heartbeat, stall=st["stall_minutes"])
    (slot_dir / "prompt.txt").write_text(prompt)
    logf = open(slot_dir / "worker.log", "ab")
    cmd = ["pi", "-p", "--session-id", f"swarm-{run_dir.name}-{fn}",
           "--name", f"swarm-{fn}", prompt]
    p = subprocess.Popen(cmd, cwd=wt, stdout=logf, stderr=subprocess.STDOUT,
                         start_new_session=True)
    slot.update(pid=p.pid, started=now(), last_seen=now(), heartbeat=str(heartbeat),
                log=str(slot_dir / "worker.log"), session=f"swarm-{run_dir.name}-{fn}")
    log(run_dir, f"slot {slot['id']} {'restarted' if restart else 'launched'} {fn} pid={p.pid} attempt={slot.get('attempts', 1)}")


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError, TypeError):
        return False


def kill_slot(slot):
    try:
        os.killpg(os.getpgid(slot["pid"]), signal.SIGTERM)
    except Exception:
        return
    for _ in range(20):
        if not pid_alive(slot["pid"]):
            return
        time.sleep(0.5)
    try:
        os.killpg(os.getpgid(slot["pid"]), signal.SIGKILL)
    except Exception:
        pass


def quota_exhausted(slot):
    try:
        tail = Path(slot["log"]).read_text(errors="ignore")[-4000:]
    except OSError:
        return False
    return "429" in tail or "UsageLimit" in tail or "usage limit" in tail.lower()


def newest_mtime(slot):
    times = []
    for p in (slot.get("heartbeat"), slot.get("log")):
        try:
            times.append(Path(p).stat().st_mtime)
        except OSError:
            pass
    return max(times) if times else 0


def terminal_status(wt, fn):
    """Return ('MATCH'|'EXHAUSTED'|None, best_c_path)."""
    d = Path(wt) / "build" / ROUND / fn
    result, best = d / "RESULT.md", d / "best.c"
    if result.exists():
        first = result.read_text(errors="ignore").splitlines()[:1]
        if first and "MATCH" in first[0] and best.exists():
            return "MATCH", best
        if first and "EXHAUSTED" in first[0]:
            return "EXHAUSTED", None
    return None, None


def readme_ledger(wt, entries):
    """Append newly matched functions to README under swarm markers."""
    p, text = Path(wt) / "README.md", (Path(wt) / "README.md").read_text()
    start, end = "<!-- swarm-matched:start -->", "<!-- swarm-matched:end -->"
    block = "\n".join(f"- `{e}`" for e in entries)
    if start in text:
        old = text.split(start, 1)[1].split(end, 1)[0].strip("\n")
        merged = (old + "\n" + block) if old else block
        text = text.replace(text.split(start, 1)[1].split(end, 1)[0], "\n" + merged + "\n")
    else:
        section = (f"\n## Recently matched by the swarm\n{start}\n{block}\n{end}\n")
        text = text.replace("<!-- decomp-progress:start -->", section + "\n<!-- decomp-progress:start -->", 1)
    p.write_text(text)


def ship_batch(run_dir, st, integration):
    """Commit integration worktree, PR into BASE, squash-merge, toast."""
    n = len(st["pending_pr"])
    run([sys.executable, "tools/decomp/progress.py", "--write"], cwd=integration)
    run(["git", "add", "-A", "--", ".", ":!tools/decomp-permuter", ":!tools/luvdis", ":!tools/agbcc", ":!baserom.gba"], cwd=integration)
    if run(["git", "status", "--porcelain"], cwd=integration).stdout.strip() == "":
        st["pending_pr"] = []
        return
    branch = f"swarm/batch-{run_dir.name}-{len(st['prs'])+1}"
    run(["git", "checkout", "-B", branch], cwd=integration)
    run(["git", "commit", "-m", f"Match {n} functions (swarm {run_dir.name})"], cwd=integration)
    run(["git", "push", "-u", "origin", branch], cwd=integration)
    body = "Swarm matched:\n" + "\n".join(f"- `{f}`" for f in st["pending_pr"])
    pr = run(["gh", "pr", "create", "--base", BASE, "--head", branch,
              "--title", f"Match {n} functions (swarm)", "--body", body], cwd=integration)
    url = pr.stdout.strip()
    log(run_dir, f"PR created: {url} (rc={pr.returncode}) {pr.stderr.strip()[:200]}")
    merged = run(["gh", "pr", "merge", "--squash", "--delete-branch", url], cwd=integration) \
        if url.startswith("http") else None
    ok = merged is not None and merged.returncode == 0
    log(run_dir, f"PR merge rc={merged.returncode if merged else '-'} ok={ok}")
    notify("gba-decomp swarm", f"{'PR merged' if ok else 'PR ready'}: {url or branch} ({n} functions)")
    st["prs"].append({"branch": branch, "url": url, "merged": ok, "functions": st["pending_pr"], "at": now()})
    st["pending_pr"] = []
    # fresh integration base for the next batch (keeps ignored asset symlinks)
    run(["git", "fetch", "origin", BASE], cwd=integration)
    run(["git", "checkout", BASE], cwd=integration)
    run(["git", "reset", "--hard", f"origin/{BASE}"], cwd=integration)
    run(["git", "clean", "-fd", "src", "include", "asm", "analysis", "docs"], cwd=integration)


def integrate_match(run_dir, st, integration, fn, best_c):
    """Re-verify in the integration tree; integrate + compare + notify."""
    v = run([sys.executable, "tools/decomp/match_function.py", fn, str(best_c)], cwd=integration, timeout=300)
    if "MATCH" not in v.stdout:
        log(run_dir, f"{fn}: worker claimed MATCH, re-verify FAILED: {v.stdout[-300:]}")
        return False
    r = run([sys.executable, "tools/decomp/integrate_c.py", fn, f"@{best_c}",
             "--kind", "semantic", "--note", f"swarm {run_dir.name}"], cwd=integration, timeout=600)
    log(run_dir, f"{fn}: integrate rc={r.returncode}")
    if r.returncode:
        log(run_dir, r.stdout[-500:] + r.stderr[-500:])
        return False
    c = run(["make", "compare"], cwd=integration, timeout=1200)
    if c.returncode:
        log(run_dir, f"{fn}: make compare FAILED, reverting integration tree")
        run(["git", "checkout", "--", "."], cwd=integration)
        run(["git", "clean", "-fd", "src"], cwd=integration)
        return False
    st["matched"].append(fn)
    st["pending_pr"].append(fn)
    readme_ledger(integration, [fn])
    notify("gba-decomp: matched!", f"{fn} now matches byte-for-byte")
    log(run_dir, f"{fn}: MATCH integrated+compare OK ({len(st['pending_pr'])}/10 toward PR)")
    return True


def watchdog_once(run_dir, st, allow_restart=True):
    """One watchdog pass. Returns list of slots needing orchestrator action."""
    actions = []
    for slot in st["slots"]:
        if slot["state"] != "running":
            continue
        wt, fn = slot["worktree"], slot["fn"]
        if not pid_alive(slot.get("pid")):
            status, _ = terminal_status(wt, fn)
            if status:
                slot["state"] = "done-" + status.lower()
                actions.append(slot)
            elif quota_exhausted(slot):
                # Brief rule: on Go usage-limit, stop dispatching entirely.
                slot["state"] = "failed-quota"
                log(run_dir, f"slot {slot['id']} {fn}: provider quota exhausted (429/%s) -> park, no restart" % "")
                actions.append(slot)
            elif allow_restart and slot.get("attempts", 1) <= st["max_restarts"]:
                slot["attempts"] = slot.get("attempts", 1) + 1
                launch_worker(run_dir, slot, st, restart=True)
            else:
                slot["state"] = "failed"
                log(run_dir, f"slot {slot['id']} {fn}: gave up after {slot.get('attempts')} attempts")
                actions.append(slot)
            continue
        stall = time.time() - newest_mtime(slot)
        if stall > st["stall_minutes"] * 60:
            log(run_dir, f"slot {slot['id']} {fn}: STALLED {stall/60:.0f}m (pid {slot['pid']}) -> kill+restart")
            kill_slot(slot)
            if allow_restart and slot.get("attempts", 1) <= st["max_restarts"]:
                slot["attempts"] = slot.get("attempts", 1) + 1
                launch_worker(run_dir, slot, st, restart=True)
            else:
                slot["state"] = "failed"
                actions.append(slot)
        else:
            slot["last_seen"] = now()
    return actions


def refill(run_dir, st, integration):
    active = [s for s in st["slots"] if s["state"] == "running"]
    free = st["agents"] - len(active)
    if free <= 0:
        return
    picks = pick_functions(free, set(st["attempted"]), integration)
    for fn in picks:
        st["attempted"].append(fn)
        wt = make_worktree(run_dir, run_dir / "wt" / fn)
        slot = {"id": len(st["slots"]), "fn": fn, "worktree": str(wt),
                "state": "running", "attempts": 1}
        st["slots"].append(slot)
        launch_worker(run_dir, slot, st)
    if not picks:
        log(run_dir, "queue exhausted: no more unmatched functions to assign")


def cmd_run(args):
    run_dir = ROOT / "build" / "swarm" / args.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "events.log").touch(exist_ok=True)
    run(["git", "fetch", "origin", BASE], cwd=ROOT)
    integration = make_worktree(run_dir, run_dir / "integration")
    st = {"run_id": run_dir.name, "base": BASE, "agents": args.agents,
          "stall_minutes": args.stall_minutes, "max_restarts": args.max_restarts,
          "started": now(), "slots": [], "attempted": [], "matched": [],
          "pending_pr": [], "prs": []}
    with Lock(run_dir):
        save_state(run_dir, st)
    log(run_dir, f"swarm up: {args.agents} agents, stall={args.stall_minutes}m, max_restarts={args.max_restarts}, base={BASE}")
    notify("gba-decomp swarm", f"{args.agents} decomp agents started")
    with Lock(run_dir):
        refill(run_dir, st, integration)
        save_state(run_dir, st)
    while True:
        time.sleep(args.poll)
        with Lock(run_dir):
            st = load_state(run_dir)
            done = watchdog_once(run_dir, st)
            for slot in done:
                if slot["state"] == "done-match":
                    fn = slot["fn"]
                    _, best = terminal_status(slot["worktree"], fn)
                    integrate_match(run_dir, st, integration, fn, best)
                    if len(st["pending_pr"]) >= 10:
                        ship_batch(run_dir, st, integration)
                elif slot["state"] == "done-exhausted":
                    log(run_dir, f"{slot['fn']}: proven exhaustion parked by worker")
            refill(run_dir, st, integration)
            save_state(run_dir, st)
            if any(s["state"] == "failed-quota" for s in st["slots"]):
                log(run_dir, "provider quota exhausted: pausing swarm (no refills/restarts until quota resets or --model/--provider switched)")
                notify("gba-decomp swarm", "Paused: provider usage limit reached")
                break
            running = sum(1 for s in st["slots"] if s["state"] == "running")
            log(run_dir, f"tick: running={running} matched={len(st['matched'])} pending_pr={len(st['pending_pr'])} prs={len(st['prs'])}")
            if running == 0 and not pick_functions(1, set(st["attempted"]), integration):
                log(run_dir, "swarm finished: queue empty")
                notify("gba-decomp swarm", "Swarm finished: queue empty")
                break


def cmd_status(args):
    run_dir = ROOT / "build" / "swarm" / args.run_id if args.run_id else \
        sorted((ROOT / "build/swarm").glob("*"))[-1]
    st = load_state(run_dir)
    print(f"run {st['run_id']} since {st['started']} base={st['base']}")
    print(f"matched={len(st['matched'])} pending_pr={len(st['pending_pr'])} prs={len(st['prs'])}")
    for s in st["slots"]:
        print(f"  slot {s['id']:>2} {s['fn']} {s['state']:<16} pid={s.get('pid')} attempts={s.get('attempts')}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="orchestrator + watchdog loop (detached use: nohup ... &)")
    r.add_argument("--agents", type=int, default=10)
    r.add_argument("--stall-minutes", type=float, default=25)
    r.add_argument("--max-restarts", type=int, default=5)
    r.add_argument("--poll", type=int, default=30)
    r.add_argument("--run-id", default=datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"))
    s = sub.add_parser("status")
    s.add_argument("--run-id")
    a = ap.parse_args()
    {"run": cmd_run, "status": cmd_status}[a.cmd](a)


if __name__ == "__main__":
    main()
