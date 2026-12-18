"""Resource sampler: one CSV row per interval until SIGTERM/SIGINT. Stdlib only.

    python loadtest/sampler.py --out results/<run>/<scenario>/resources.csv \
        --gunicorn-pidfile results/<run>/gunicorn.pid --celery-pidfile results/<run>/celery.pid \
        [--psql "docker exec -i laverna-loadtest-pg psql -U laverna_loadtest -d laverna_loadtest -tAc"] \
        [--redis "docker exec -i laverna-loadtest-redis redis-cli"]

On the staging VPS run it on the server with that host's commands, e.g.
    --psql "sudo -u postgres psql -d laverna -tAc" --redis "redis-cli" \
    --gunicorn-pid $(systemctl show -p MainPID --value laverna-web) \
    --celery-pid $(systemctl show -p MainPID --value laverna-worker)

Columns: host CPU %, memory used/available, swap used (MB), load average;
gunicorn master+workers: worker count, RSS, worker PIDs never seen before
(= restarts after the first sample); Celery worker tree RSS and its cgroup
memory (what MemoryMax counts); Postgres connections; Celery queue length;
gallery photos still waiting for a face scan. DB/Redis are read every
--slow-every samples (each read spawns a process).
"""

import argparse
import csv
import os
import shlex
import signal
import subprocess
import time
from pathlib import Path

FIELDS = [
    "ts", "cpu_pct", "mem_used_mb", "mem_avail_mb", "swap_used_mb", "load1",
    "gunicorn_workers", "gunicorn_rss_mb", "gunicorn_pss_mb", "gunicorn_master_rss_mb",
    "gunicorn_worker_max_rss_mb", "gunicorn_new_pids",
    "celery_procs", "celery_rss_mb", "celery_cgroup_mb", "celery_cgroup_peak_mb",
    "db_conns", "celery_queue", "face_pending",
    "gunicorn_cgroup_mb", "gunicorn_cgroup_peak_mb",
]
_stop = False


def _on_signal(*_):
    global _stop
    _stop = True


def cpu_times():
    with open("/proc/stat") as f:
        parts = [int(x) for x in f.readline().split()[1:]]
    idle = parts[3] + parts[4]
    return sum(parts), idle


def meminfo():
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            key, value = line.split(":", 1)
            info[key] = int(value.split()[0]) // 1024
    return info


def children_map():
    kids = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat") as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            continue
        kids.setdefault(ppid, []).append(int(entry))
    return kids


def tree(pid, kids):
    out, stack = [], [pid]
    while stack:
        p = stack.pop()
        out.append(p)
        stack.extend(kids.get(p, []))
    return out


def rss_mb(pid):
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    return 0.0


def pss_mb(pid):
    """Proportional set size: shared pages split between the processes sharing them."""

    try:
        with open(f"/proc/{pid}/smaps_rollup") as f:
            for line in f:
                if line.startswith("Pss:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    return 0.0


def cgroup_memory(pid):
    """(current, peak) MB of the cgroup the process runs in (cgroup v2)."""

    try:
        with open(f"/proc/{pid}/cgroup") as f:
            path = f.read().strip().split("::", 1)[1]
        base = Path("/sys/fs/cgroup") / path.lstrip("/")
        current = int((base / "memory.current").read_text()) / 2**20
        peak_file = base / "memory.peak"
        peak = int(peak_file.read_text()) / 2**20 if peak_file.exists() else ""
        return round(current, 1), (round(peak, 1) if peak != "" else "")
    except (OSError, IndexError, ValueError):
        return "", ""


def read_pid(args_pid, pidfile):
    if args_pid:
        return int(args_pid)
    if pidfile:
        try:
            return int(Path(pidfile).read_text().strip())
        except (OSError, ValueError):
            return None
    return None


def run_cmd(prefix, args):
    if not prefix:
        return ""
    try:
        out = subprocess.run(shlex.split(prefix) + list(args), capture_output=True, text=True, timeout=5)
        return out.stdout.strip().splitlines()[0] if out.returncode == 0 and out.stdout.strip() else ""
    except (OSError, subprocess.TimeoutExpired, IndexError):
        return ""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--slow-every", type=int, default=2)
    parser.add_argument("--gunicorn-pid")
    parser.add_argument("--gunicorn-pidfile")
    parser.add_argument("--celery-pid")
    parser.add_argument("--celery-pidfile")
    parser.add_argument("--psql", default="")
    parser.add_argument("--db-name", default="laverna_loadtest")
    parser.add_argument("--redis", default="")
    parser.add_argument("--gunicorn-cgroup", action="store_true",
                        help="gunicorn runs in its own memory-capped scope: record that cgroup's memory")
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)

    seen_workers = None
    new_pids = 0
    slow = {"db_conns": "", "celery_queue": "", "face_pending": ""}
    prev_total, prev_idle = cpu_times()
    n = 0
    with open(args.out, "w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        while not _stop:
            time.sleep(args.interval)
            total, idle = cpu_times()
            cpu = 100.0 * (1 - (idle - prev_idle) / max(1, total - prev_total))
            prev_total, prev_idle = total, idle
            mem = meminfo()
            kids = children_map()

            row = {
                "ts": round(time.time(), 2), "cpu_pct": round(cpu, 1),
                "mem_used_mb": mem["MemTotal"] - mem["MemAvailable"], "mem_avail_mb": mem["MemAvailable"],
                "swap_used_mb": mem["SwapTotal"] - mem["SwapFree"], "load1": os.getloadavg()[0],
            }

            gpid = read_pid(args.gunicorn_pid, args.gunicorn_pidfile)
            if gpid:
                workers = kids.get(gpid, [])
                if seen_workers is None:
                    seen_workers = set(workers)
                else:
                    fresh = set(workers) - seen_workers
                    new_pids += len(fresh)
                    seen_workers |= fresh
                procs = tree(gpid, kids)
                row.update(gunicorn_workers=len(workers), gunicorn_new_pids=new_pids,
                           gunicorn_rss_mb=round(sum(rss_mb(p) for p in procs), 1),
                           gunicorn_pss_mb=round(sum(pss_mb(p) for p in procs), 1),
                           gunicorn_master_rss_mb=round(rss_mb(gpid), 1),
                           gunicorn_worker_max_rss_mb=round(max((rss_mb(p) for p in workers), default=0), 1))
                if args.gunicorn_cgroup:
                    current, peak = cgroup_memory(gpid)
                    row.update(gunicorn_cgroup_mb=current, gunicorn_cgroup_peak_mb=peak)

            cpid = read_pid(args.celery_pid, args.celery_pidfile)
            if cpid:
                procs = tree(cpid, kids)
                current, peak = cgroup_memory(cpid)
                row.update(celery_procs=len(procs), celery_rss_mb=round(sum(rss_mb(p) for p in procs), 1),
                           celery_cgroup_mb=current, celery_cgroup_peak_mb=peak)

            if n % max(1, args.slow_every) == 0:
                slow["db_conns"] = run_cmd(
                    args.psql, [f"select count(*) from pg_stat_activity where datname = '{args.db_name}'"])
                slow["face_pending"] = run_cmd(
                    args.psql, ["select count(*) from gallery_media where face_scan_status = 'PENDING'"])
                slow["celery_queue"] = run_cmd(args.redis, ["llen", "celery"])
            row.update(slow)
            writer.writerow(row)
            handle.flush()
            n += 1


if __name__ == "__main__":
    main()
