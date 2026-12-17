"""Write the load-test report (docs/18_LOAD_TEST_REPORT.md) from one run folder. Stdlib only.

    python loadtest/report.py --run-dir loadtest/results/<run> [--out docs/18_LOAD_TEST_REPORT.md]
                              [--notes loadtest/report_notes.md]

Reads environment.json, seed.json (counts only: the password and tokens are
never written), and per scenario k6's raw.csv.gz / summary.json, the sampler's
resources.csv, verify.json / drain.json, plus file_cleanup.json. --notes adds a
hand-written analysis (bottlenecks, recommendations) after the measured part.
Without --out the report goes to <run>/REPORT.md.
"""

import argparse
import csv
import gzip
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TITLES = {
    "login": "e. Login + dashboard", "rsvp": "a. RSVP burst", "rsvp_venue": "a2. RSVP from one IP (venue Wi-Fi)",
    "bulk": "d. Bulk SMS send (mocked)", "selfie": "b. Selfie search", "selfie_venue": "b2. Selfie from one IP (venue Wi-Fi)",
    "selfie_ramp": "b3. Selfie concurrency ramp", "upload": "c. Photo upload + face-scan queue",
    "ramp": "Ramp: mixed traffic until it breaks",
}
ORDER = ["rsvp", "rsvp_venue", "selfie", "selfie_venue", "selfie_ramp", "upload", "bulk", "login", "ramp"]


# ------------------------------------------------------------------ loading
def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    k = (len(values) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return values[lo] if lo == hi else values[lo] + (values[hi] - values[lo]) * (k - lo)


def read_raw(path):
    """HTTP samples and app_errors from k6's CSV output (url column ignored: it holds tokens)."""

    samples, errors = [], Counter()
    if not path.exists():
        return samples, errors
    with gzip.open(path, "rt", newline="") as handle:
        for row in csv.DictReader(handle):
            metric = row.get("metric_name")
            if metric not in ("http_req_duration", "app_errors"):
                continue
            tags = dict(p.split("=", 1) for p in (row.get("extra_tags") or "").split("&") if "=" in p)
            if metric == "app_errors":
                errors[(tags.get("ep", "?"), row.get("status") or tags.get("status", "?"),
                        re.sub(r"\d+", "N", tags.get("reason", "?")))] += int(float(row.get("metric_value") or 1))
                continue
            samples.append({
                "t": float(row["timestamp"]), "ms": float(row["metric_value"]),
                "status": row.get("status") or "0", "ep": tags.get("ep", row.get("name", "?")),
                "expected": (row.get("expected_response") or "true") == "true",
                "scenario": row.get("scenario", ""),
            })
    return samples, errors


def read_resources(path):
    rows = []
    if path.exists():
        with open(path, newline="") as handle:
            rows = list(csv.DictReader(handle))
    return rows


def peak(rows, key):
    vals = [float(r[key]) for r in rows if r.get(key) not in (None, "")]
    return max(vals) if vals else None


def first_last(rows, key):
    vals = [r[key] for r in rows if r.get(key) not in (None, "")]
    return (vals[0], vals[-1]) if vals else (None, None)


# ------------------------------------------------------------------ helpers
def ms(v):
    return "-" if v is None else (f"{v / 1000:.2f} s" if v >= 1000 else f"{v:.0f} ms")


def num(v, unit=""):
    return "-" if v is None else f"{v:,.0f}{unit}"


def verdict(ok):
    return "**PASS**" if ok else "**FAIL**"


# Login target: PBKDF2 at Django's default is kept (decision 2026-12-17, B7), so a login
# costs ~0.4 s of CPU and its target is p95 < 1.5 s; the other dashboard calls keep 500 ms.
LOGIN_P95_MS = 1500
DASHBOARD_P95_MS = 500
NOTE_SECTIONS = ("preamble", "memory", "analysis", "staging", "caveats")


def split_notes(text):
    """Split a notes file into its marked sections.

    Markers are HTML comments on their own line: <!-- report:NAME -->, NAME one of
    NOTE_SECTIONS. Text before the first marker counts as "analysis" (older notes files
    have no markers). An HTML comment before the first marker is ignored.
    """

    import re

    parts = {name: "" for name in NOTE_SECTIONS}
    if not text:
        return parts
    marker = re.compile(r"^<!-- report:([a-z]+) -->$", re.M)
    found = list(marker.finditer(text))
    head = text[:found[0].start()] if found else text
    head = re.sub(r"<!--.*?-->", "", head, flags=re.S)
    parts["analysis"] = head.strip()
    for i, m in enumerate(found):
        name = m.group(1)
        if name not in parts:
            raise ValueError(f"unknown notes section {name!r} (known: {', '.join(NOTE_SECTIONS)})")
        end = found[i + 1].start() if i + 1 < len(found) else len(text)
        body = text[m.end():end].strip()
        parts[name] = (parts[name] + "\n\n" + body).strip() if parts[name] else body
    return parts


def endpoint_table(samples):
    by_ep = defaultdict(list)
    for s in samples:
        by_ep[s["ep"]].append(s)
    out = ["| Endpoint | Requests | RPS | p50 | p95 | p99 | max | Errors | Status codes |",
           "|---|---:|---:|---:|---:|---:|---:|---:|---|"]
    for ep, rows in sorted(by_ep.items()):
        times = [r["ms"] for r in rows]
        span = max(1.0, max(r["t"] for r in rows) - min(r["t"] for r in rows))
        failed = sum(1 for r in rows if not r["expected"])
        codes = Counter(r["status"] for r in rows)
        out.append(f"| `{ep}` | {len(rows):,} | {len(rows) / span:.1f} | {ms(pct(times, 50))} | {ms(pct(times, 95))} | "
                   f"{ms(pct(times, 99))} | {ms(max(times))} | {100 * failed / len(rows):.2f} % | "
                   + ", ".join(f"{c}×{n}" for c, n in sorted(codes.items())) + " |")
    return out


def resources_line(rows):
    if not rows:
        return ["Resources: not sampled (remote run: sample on the server, see README)."]
    workers = [int(float(r["gunicorn_workers"])) for r in rows if r.get("gunicorn_workers")]
    return [
        "| Peak CPU | Peak RAM used | Peak swap | Gunicorn RSS (PSS) | Largest worker | Workers (min-max) | New worker PIDs | "
        "Celery RSS | Celery cgroup peak | DB connections | Queue | Photos waiting for scan |",
        "|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|",
        f"| {num(peak(rows, 'cpu_pct'), ' %')} | {num(peak(rows, 'mem_used_mb'), ' MB')} | "
        f"{num(peak(rows, 'swap_used_mb'), ' MB')} | {num(peak(rows, 'gunicorn_rss_mb'), ' MB')} "
        f"({num(peak(rows, 'gunicorn_pss_mb'), ' MB')}) | {num(peak(rows, 'gunicorn_worker_max_rss_mb'), ' MB')} | "
        f"{(min(workers), max(workers)) if workers else '-'} | {first_last(rows, 'gunicorn_new_pids')[1] or 0} | "
        f"{num(peak(rows, 'celery_rss_mb'), ' MB')} | "
        f"{num(peak(rows, 'celery_cgroup_peak_mb') or peak(rows, 'celery_cgroup_mb'), ' MB')} | "
        f"{num(peak(rows, 'db_conns'))} | {num(peak(rows, 'celery_queue'))} | {num(peak(rows, 'face_pending'))} |",
    ]


def errors_block(errors, limit=8):
    if not errors:
        return []
    out = ["", "Error responses (endpoint, status, API error key: message):", ""]
    for (ep, status, reason), n in errors.most_common(limit):
        out.append(f"- `{ep}` {status} × {n}: `{reason}`")
    return out


def by(samples, **match):
    return [s for s in samples if all(s.get(k) == v for k, v in match.items())]


def p95(samples):
    return pct([s["ms"] for s in samples], 95)


def fail_rate(samples):
    return (sum(1 for s in samples if not s["expected"]) / len(samples)) if samples else None


# ------------------------------------------------------------------ scenarios
def targets_for(name, samples, run, sc_dir):
    """[(target text, measured text, ok or None)] for one scenario."""

    rows = []
    if name == "rsvp":
        fr = fail_rate(samples)
        rows.append(("error rate < 1 %", f"{100 * fr:.2f} %" if fr is not None else "-", fr is not None and fr < 0.01))
        for ep in ("rsvp_get", "rsvp_post"):
            v = p95(by(samples, ep=ep))
            rows.append((f"`{ep}` p95 < 1 s", ms(v), v is not None and v < 1000))
    elif name == "selfie":
        five = sum(1 for s in samples if s["status"].startswith("5") or s["status"] == "0")
        rows.append(("no 5xx", f"{five} (5xx or dropped connections)", five == 0))
        for sc in ("selfie10", "selfie20"):
            v = p95(by(samples, ep="selfie", scenario=sc))
            if v is not None:
                rows.append((f"selfie p95 < 10 s ({sc[6:]} concurrent)", ms(v), v < 10000))
        v = p95([s for s in samples if s["scenario"] == "probe"])
        rows.append(("probe (health + RSVP page) p95 < 1 s while selfies run", ms(v), v is not None and v < 1000))
    elif name == "upload":
        ups = by(samples, ep="upload")
        ok = sum(1 for s in ups if s["status"] == "201")
        rows.append(("all uploads succeed", f"{ok} of {len(ups)} answered 201", bool(ups) and ok == len(ups)))
        drain = load_json(sc_dir / "drain.json", {})
        rows.append(("face-scan queue drains", f"{'drained' if drain.get('drained') else 'NOT drained'} after "
                     f"{drain.get('seconds', '-')} s (left {drain.get('pending_left', '-')})", bool(drain.get("drained"))))
        res = read_resources(sc_dir / "resources.csv")
        mem = peak(res, "celery_cgroup_peak_mb") or peak(res, "celery_cgroup_mb") or peak(res, "celery_rss_mb")
        rows.append(("worker memory < 2 GB", num(mem, " MB"), mem is not None and mem < 2048))
    elif name == "bulk":
        ver = load_json(sc_dir / "verify.json", {})
        for key in ("single", "double"):
            v = ver.get(key)
            if not v:
                continue
            rows.append((f"{key}: no duplicate sends",
                         f"{v['guests_with_duplicate_sends']} duplicate guests, {v['mock_duplicate_numbers']} duplicate SMS",
                         v["no_duplicates"]))
            rows.append((f"{key}: quota used = SMS sent", f"quota {v['quota_used']}, sent {v['sms_sent']}, "
                         f"mock {v['mock_sms_for_these_guests']}", v["quota_matches"]))
            rows.append((f"{key}: every guest reached", f"{v['guests_with_one_send']} of {v['guests']}",
                         v["all_guests_reached"]))
    elif name == "login":
        fr = fail_rate(samples)
        rows.append(("error rate < 1 %", f"{100 * fr:.2f} %" if fr is not None else "-", fr is not None and fr < 0.01))
        for ep in ("login", "me", "overview", "invitation_overview", "event_dashboard", "event_charts"):
            v = p95(by(samples, ep=ep))
            if ep == "login":
                ok = v is not None and v < LOGIN_P95_MS
                rows.append((f"`login` p95 < {LOGIN_P95_MS / 1000:g} s (B7: PBKDF2 kept; was < 500 ms)", ms(v),
                             "PASS (small margin)" if ok and v >= 0.85 * LOGIN_P95_MS else ok))
            else:
                rows.append((f"`{ep}` p95 < {DASHBOARD_P95_MS} ms", ms(v), v is not None and v < DASHBOARD_P95_MS))
    return rows


def ramp_steps(samples, step_s):
    if not samples:
        return []
    t0 = min(s["t"] for s in samples)
    buckets = defaultdict(list)
    for s in samples:
        buckets[int((s["t"] - t0) // step_s)].append(s)
    steps = []
    for i in sorted(buckets):
        b = buckets[i]
        steps.append({"step": i, "rps": len(b) / step_s, "p95": p95(b), "fail": fail_rate(b),
                      "five": sum(1 for s in b if s["status"].startswith("5") or s["status"] == "0"),
                      "throttled": sum(1 for s in b if s["status"] == "429")})
    return steps


def selfie_steps(samples, res_rows):
    """Selfie p95 per concurrency step (ramp adds 5 VUs every 30 s)."""

    sel = by(samples, ep="selfie")
    if not sel:
        return []
    t0 = min(s["t"] for s in samples)
    buckets = defaultdict(list)
    for s in sel:
        buckets[int((s["t"] - t0) // 30)].append(s)
    probe = [s for s in samples if s["scenario"] == "probe"]
    out = []
    for i in sorted(buckets):
        pb = [s for s in probe if i * 30 <= s["t"] - t0 < (i + 1) * 30]
        out.append({"vus": min(40, 5 * (i + 1)), "n": len(buckets[i]), "p95": p95(buckets[i]),
                    "probe_p95": p95(pb), "five": sum(1 for s in buckets[i] if s["status"][:1] in "50")})
    return out


# ------------------------------------------------------------------ report
def worker_crashes(run: Path) -> Counter:
    """Worker deaths and timeouts in a run's gunicorn log."""

    found = Counter()
    log = run / "gunicorn-error.log"
    if log.exists():
        for line in log.read_text(errors="ignore").splitlines():
            for key in ("SIGSEGV", "SIGABRT", "SIGKILL", "WORKER TIMEOUT"):
                if key in line:
                    found[key] += 1
    return found


def build(run_dir: Path, notes: str | None, replace=None, extras=None) -> str:
    replace = replace or {}
    extras = extras or []
    sections = split_notes(notes)

    def scdir(name):
        return (replace[name] / name) if name in replace else run_dir / name

    env = load_json(run_dir / "environment.json", {})
    seed = load_json(run_dir / "seed.json", {})
    selfie_seed = seed.get("selfie", {})
    remote = run_dir.name.endswith("-remote")
    smoke = bool(env.get("smoke")) or "-smoke" in run_dir.name
    L = []
    w = L.append

    w("# 18. Load-test report")
    w("")
    w(f"Run `{run_dir.name}`, commit `{env.get('git_commit', '?')}`. Generated by `loadtest/report.py` from "
      "`loadtest/results/` (git-ignored); re-run with `loadtest/run.sh`.")
    w("")
    if sections["preamble"]:
        w(sections["preamble"])
        w("")
    if smoke:
        w("> **SMOKE RUN: kit check only.** Tiny data and 20–30 second profiles; the numbers say nothing about capacity.")
        w("")
    if not remote:
        w("> **These are laptop numbers, NOT VPS numbers.** The app, Postgres, Redis, the Celery worker and the load "
          "generator all share one machine, with no nginx and no TLS. Use them to compare runs and to find "
          "bottlenecks; size the VPS from the staging re-run (section 9).")
        w("")

    # 1. Environment
    w("## 1. Environment")
    w("")
    w("| Item | Value |")
    w("|---|---|")
    items = [
        ("Machine", env.get("host_kind", "remote target" if remote else "?")),
        ("CPU", f"{env.get('cpu_model', '?')} ({env.get('cpu_cores', '?')} logical cores)"),
        ("RAM / swap", f"{num(env.get('ram_mb'), ' MB')} / {num(env.get('swap_mb'), ' MB')}"),
        ("Gunicorn", f"{env.get('gunicorn', '?')}, `{env.get('gunicorn_flags', '?')}`, {env.get('gunicorn_bind', '')}"),
        ("Celery", env.get("celery", "?")),
        ("Celery beat", env.get("celery_beat", "?")),
        ("Database", f"{env.get('database', '?')[:60]}; {env.get('db_location', '')}"),
        ("Redis", env.get("redis", "?") + " (cache, throttles, broker)"),
        ("Storage", env.get("storage", "?")),
        ("DEBUG at runtime", env.get("debug", "?")),
        ("SMS / email / payments", f"{env.get('sms', '?')} / {env.get('email', '?')} / {env.get('payments', '?')}"),
        ("Face library (web process)", env.get("face_library_web", "?")),
        ("Load generator", f"k6 `{env.get('k6', '?')}` in Docker, host network"),
        ("Safety guard", env.get("guard", "?")),
    ]
    for k, v in items:
        w(f"| {k} | {v} |")
    w("")
    w(f"Seed: {len(seed.get('organizers', []))} organizers, {len(seed.get('rsvp', {}).get('tokens', []))} RSVP guests, "
      f"{sum(b.get('guests', 0) for b in seed.get('bulk', {}).values())} bulk-send guests, selfie gallery "
      f"{selfie_seed.get('gallery_photos', '?')} photos / {selfie_seed.get('embeddings', '?')} face embeddings "
      f"(synthetic), **face fixtures: {selfie_seed.get('face_fixtures', 0)}**, upload photos "
      f"{len(seed.get('upload_files', []))} distinct generated JPEGs of about "
      f"{(seed.get('upload_file_bytes', 0) / max(1, len(seed.get('upload_files', [])))) / 2**20:.1f} MB.")
    w("")
    w(f"Throttles in force (the production defaults): `{json.dumps(env.get('throttles', {}))}`.")
    w("")

    # 2. Summary
    summary_rows, scen_data = [], {}
    for name in ORDER:
        sc_dir = scdir(name)
        if not sc_dir.is_dir():
            continue
        samples, errors = read_raw(sc_dir / "raw.csv.gz")
        scen_data[name] = (samples, errors)
        for target, measured, ok in targets_for(name, samples, run_dir, sc_dir):
            summary_rows.append((TITLES[name], target, measured, ok))
    selfie_partial = selfie_seed.get("face_fixtures", 0) == 0
    selfie_no_lib = env.get("face_library_web") is False or selfie_seed.get("face_library") is False

    w("## 2. Results against the targets")
    w("")
    w("| Scenario | Target | Measured | Result |")
    w("|---|---|---|---|")
    for title, target, measured, ok in summary_rows:
        if title.startswith("b.") and selfie_no_lib:
            result = "**NOT VERIFIED** (face library missing)"
        elif title.startswith("b.") and selfie_partial and ok:
            result = "PASS (generated images, no real faces)"
        elif isinstance(ok, str):
            result = ok
        else:
            result = verdict(ok)
        w(f"| {title} | {target} | {measured} | {result} |")
    w("")

    # 3. Per scenario
    w("## 3. Scenarios")
    for name in ORDER:
        if name not in scen_data:
            continue
        samples, errors = scen_data[name]
        sc_dir = scdir(name)
        w("")
        w(f"### {TITLES[name]}")
        w("")
        if name in replace:
            w(f"> Measured in a separate run `{replace[name].name}` on the same machine with the same settings, "
              "after a kit fix (in the baseline run this step failed inside k6 before sending any request).")
            w("")
        if name.startswith("selfie"):
            if selfie_no_lib:
                w("> **The face library did not load: selfie search was NOT exercised; no PASS is reported.**")
                w("")
            if selfie_partial:
                sel = by(samples, ep="selfie")
                n200 = sum(1 for s in sel if s["status"] == "200")
                n400 = sum(1 for s in sel if s["status"] == "400")
                w("> **No face photos in `loadtest/fixtures/faces/`: the selfies were generated images with no real "
                  f"face.** Of {len(sel)} selfie requests, {n400} answered 400 `no_face_detected` (face DETECTION "
                  f"only, counted as expected) and {n200} answered 200 because the detector found a false \"face\" "
                  "in a generated image, so ENCODING (10 jitters) and MATCHING ran for those. Real faces, real "
                  "matches and group selfies were NOT exercised; real selfie latency is likely closer to the 200 "
                  "answers than to the 400 ones.**")
                w("")
        exit_code = (sc_dir / "k6.exit").read_text().strip() if (sc_dir / "k6.exit").exists() else "?"
        w(f"k6 exit code {exit_code} (99 = a threshold failed). {len(samples):,} HTTP requests.")
        w("")
        if samples:
            L.extend(endpoint_table(samples))
            w("")
        L.extend(resources_line(read_resources(sc_dir / "resources.csv")))
        L.extend(errors_block(errors))
        if name == "bulk":
            ver = load_json(sc_dir / "verify.json", {})
            if ver:
                w("")
                w("Database and mock-log check (`verify.py`):")
                w("")
                w("| Run | Guests | One send | None | Duplicates | SMS sent | Quota used | Mock SMS | Sends by status |")
                w("|---|---:|---:|---:|---:|---:|---:|---:|---|")
                for key in ("single", "double"):
                    v = ver.get(key)
                    if v:
                        w(f"| {key} | {v['guests']} | {v['guests_with_one_send']} | {v['guests_with_no_send']} | "
                          f"{v['guests_with_duplicate_sends']} | {v['sms_sent']} | {v['quota_used']} | "
                          f"{v['mock_sms_for_these_guests']} | {v['invitation_sends_by_status']} |")
            log = (sc_dir / "k6.log").read_text(errors="ignore") if (sc_dir / "k6.log").exists() else ""
            stops = [line.split("msg=")[-1].strip('"') for line in log.splitlines() if "stopped after" in line]
            if stops:
                w("")
                w("Loops that stopped early (the page shows \"Sending was interrupted\"): " + "; ".join(stops))
        if name == "upload":
            ver = load_json(sc_dir / "verify.json", {})
            if ver:
                w("")
                w("Stored per organizer (`verify.py`): " + "; ".join(
                    f"…{k}: {v['stored']} stored, scan {v['face_scan']}, missing files {v['missing_files']}"
                    for k, v in ver.items()))
        if name == "ramp":
            step = 15 if smoke else 30
            steps = ramp_steps([s for s in samples if s["ep"] != "login"], step)
            if steps:
                good = [s for s in steps if s["p95"] is not None and s["p95"] < 1000 and (s["fail"] or 0) < 0.01]
                ok2 = [s for s in steps if s["p95"] is not None and s["p95"] < 2000 and (s["fail"] or 0) < 0.05]
                w("")
                w(f"Per {step}-second step: offered load, p95, failures.")
                w("")
                w("| Step | Achieved req/s | p95 | Failed | 5xx/network | 429 |")
                w("|---:|---:|---:|---:|---:|---:|")
                for s in steps:
                    w(f"| {s['step']} | {s['rps']:.0f} | {ms(s['p95'])} | {100 * (s['fail'] or 0):.1f} % | {s['five']} | "
                      f"{s['throttled']} |")
                w("")
                w(f"**Sustainable (p95 < 1 s, errors < 1 %): up to about "
                  f"{max((s['rps'] for s in good), default=0):.0f} req/s. Degraded but working (p95 < 2 s, errors < 5 %): "
                  f"up to about {max((s['rps'] for s in ok2), default=0):.0f} req/s.** "
                  + ("The run was stopped by the abort threshold." if exit_code == "99" else
                     "The run reached RAMP_MAX without breaking: the limit is higher than tested."))
        if name == "selfie_ramp":
            steps = selfie_steps(samples, read_resources(sc_dir / "resources.csv"))
            if steps:
                w("")
                w("| Concurrent selfies | Requests | Selfie p95 | Probe p95 | 5xx |")
                w("|---:|---:|---:|---:|---:|")
                for s in steps:
                    w(f"| {s['vus']} | {s['n']} | {ms(s['p95'])} | {ms(s['probe_p95'])} | {s['five']} |")
    w("")

    for title, ex_dir in extras:
        samples, errors = read_raw(ex_dir / "raw.csv.gz")
        env_x = load_json(ex_dir.parent / "environment.json", {})
        w("")
        w(f"### {title}")
        w("")
        crashes = worker_crashes(ex_dir.parent)
        w(f"Run `{ex_dir.parent.name}`, gunicorn `{env_x.get('gunicorn_flags', '?')}`; worker crashes in that run: "
          + (", ".join(f"{k} × {v}" for k, v in crashes.items()) or "none") + f". {len(samples):,} HTTP requests.")
        w("")
        if samples:
            L.extend(endpoint_table(samples))
            w("")
        L.extend(resources_line(read_resources(ex_dir / "resources.csv")))
        L.extend(errors_block(errors))
        if "ramp" in ex_dir.name:
            steps = selfie_steps(samples, None)
            if steps:
                w("")
                w("| Concurrent selfies | Requests | Selfie p95 | Probe p95 | 5xx |")
                w("|---:|---:|---:|---:|---:|")
                for st in steps:
                    w(f"| {st['vus']} | {st['n']} | {ms(st['p95'])} | {ms(st['probe_p95'])} | {st['five']} |")
    w("")

    # 4. File cleanup
    fc = load_json(run_dir / "file_cleanup.json")
    if fc:
        w("## 4. Delete paths and stored files")
        w("")
        w("Every path was run for real on the throwaway database and local media folder "
          "(`loadtest/check_file_cleanup.py`). \"Left on disk\" lists files owned by the deleted objects that "
          "were still in storage afterwards.")
        w("")
        w("| Path | Route | Result | Left on disk | Error |")
        w("|---|---|---|---|---|")
        for r in fc:
            w(f"| `{r['case']}` | {r['route']} | {'OK' if r['ok'] else '**LEAVES FILES**' if r['left_on_disk'] and not r['error'] else '**FAILS**'} | "
              f"{', '.join(r['left_on_disk']) or '-'} | {r['error'] or '-'} |")
        w("")

    # 5. Automatic evidence for suspected problems
    w("## 5. Evidence collected automatically")
    w("")
    found = False
    up = scen_data.get("upload", ([], Counter()))[0]
    up429 = sum(1 for s in by(up, ep="upload") if s["status"] == "429")
    if up429:
        found = True
        w(f"- **Upload throttle:** {up429} of {len(by(up, ep='upload'))} uploads answered 429 (`upload` = "
          f"{env.get('throttles', {}).get('upload', '?')} per user) while the gallery page uploads 3 at a time "
          "with no automatic retry; the organizer has to press \"Retry failed\".")
    bulk = scen_data.get("bulk", ([], Counter()))[0]
    b429 = sum(1 for s in by(bulk, ep="bulk_batch") if s["status"] == "429")
    if b429:
        found = True
        w(f"- **Bulk-send throttle:** {b429} bulk batch requests answered 429 (`send` = "
          f"{env.get('throttles', {}).get('send', '?')} per user); the page stops at the first error "
          "(\"Sending was interrupted\").")
    for name, label in (("rsvp_venue", "RSVP"), ("selfie_venue", "selfie")):
        s_ = scen_data.get(name, ([], Counter()))[0]
        n429 = sum(1 for s in s_ if s["status"] == "429")
        if n429:
            found = True
            w(f"- **One shared IP ({label}):** {n429} of {len(s_)} requests answered 429 when every guest comes "
              "from one address (venue Wi-Fi, mobile carrier NAT).")
    if fc and any(not r["ok"] for r in fc):
        found = True
        bad = [r["case"] for r in fc if not r["ok"]]
        w(f"- **Delete paths:** {len(bad)} of {len(fc)} paths leave files on disk or fail: "
          + ", ".join(f"`{b}`" for b in bad) + " (section 4).")
    for run in [run_dir] + sorted({d for d in replace.values()} | {d.parent for _, d in extras}):
        crashes = worker_crashes(run)
        if crashes:
            found = True
            w(f"- **Gunicorn workers died or timed out in run `{run.name}`** "
              f"(`{load_json(run / 'environment.json', {}).get('gunicorn_flags', '?')}`): "
              + ", ".join(f"{k} × {v}" for k, v in crashes.items()) + " (gunicorn-error.log).")
    if not found:
        w("Nothing flagged automatically.")
    w("")

    # 6. Memory-based sizing
    all_res = []
    for name in ORDER:
        all_res += read_resources(scdir(name) / "resources.csv")
    for _, ex_dir in extras:
        all_res += read_resources(ex_dir / "resources.csv")
    g_rss = peak(all_res, "gunicorn_rss_mb")
    workers = max((int(float(r["gunicorn_workers"])) for r in all_res if r.get("gunicorn_workers")), default=0)
    c_mem = peak(all_res, "celery_cgroup_peak_mb") or peak(all_res, "celery_rss_mb")
    if sections["memory"]:
        w("## 6. Memory budget from the measured peaks")
        w("")
        w(sections["memory"])
        w("")
    elif g_rss and workers:
        # Largest single worker when sampled (worst case: every worker has served a selfie),
        # else the average share with the master included.
        per_worker = peak(all_res, "gunicorn_worker_max_rss_mb") or g_rss / workers
        w("## 6. Memory budget from the measured peaks")
        w("")
        w(f"Peak gunicorn RSS {g_rss:,.0f} MB for {workers} workers + master; largest single worker "
          f"{per_worker:,.0f} MB (the face library stays loaded in every web worker that served a selfie, so "
          f"this is what each worker costs once selfies have run); peak Celery worker {num(c_mem, ' MB')} "
          "(cap 2 GB). Budget assumed for Postgres (shared_buffers + connections) 700 MB, Redis 100 MB, "
          "nginx + OS 600 MB, 15 % headroom.")
        w("")
        w("| VPS RAM | Left for gunicorn after worker cap 2 GB and the rest | Gunicorn workers that fit |")
        w("|---:|---:|---:|")
        for ram in (4096, 8192):
            left = ram * 0.85 - 2048 - 700 - 100 - 600
            w(f"| {ram // 1024} GB | {left:,.0f} MB | {max(0, int(left // per_worker))} |")
        w("")
        w("(Memory only. CPU decides how many of these are useful: see the analysis.)")
        w("")

    # 7. Notes (hand-written analysis)
    if sections["analysis"]:
        w(sections["analysis"])
        w("")

    # 8. Re-run and caveats
    w("## 9. Re-running on the staging VPS")
    w("")
    w("See `loadtest/README.md` (section \"Staging\") for the full steps. In short: seed on the VPS, copy the seed "
      "folder back, run k6 from your machine against the allow-listed host, sample on the VPS, send back the folder.")
    w("")
    w("```bash")
    w("# on the VPS (staging env; real SMS/email/live keys must be absent or the guard refuses):")
    w("cd /srv/laverna/current/backend && set -a && . /srv/laverna/shared/laverna.env && set +a")
    w("LOADTEST_CONFIRM=yes PYTHONPATH=.:/srv/laverna/loadtest venv/bin/python /srv/laverna/loadtest/seed.py \\")
    w("    --remote --run-dir /srv/laverna/loadtest/results/staging-seed")
    w("venv/bin/python /srv/laverna/loadtest/sampler.py --out /srv/laverna/loadtest/results/staging-seed/resources.csv \\")
    w("    --gunicorn-pid $(systemctl show -p MainPID --value laverna-web) \\")
    w("    --celery-pid $(systemctl show -p MainPID --value laverna-worker) \\")
    w("    --psql 'sudo -u postgres psql -d laverna -tAc' --db-name laverna --redis redis-cli &")
    w("# on your machine, after copying staging-seed/ back:")
    w("LOADTEST_TARGET=https://staging.<domain> LOADTEST_ALLOWED_HOSTS=staging.<domain> LOADTEST_CONFIRM=yes \\")
    w("LOADTEST_ORIGIN=https://staging.<domain> LOADTEST_PROXY_SECRET=<staging PROXY_SHARED_SECRET, if set> \\")
    w("LOADTEST_HOST_KIND='staging VPS' loadtest/run.sh --remote --seed-dir staging-seed all")
    w("# afterwards on the VPS: python /srv/laverna/loadtest/cleanup.py --remote --apply (LOADTEST_CONFIRM=yes)")
    w("```")
    w("")
    if sections["staging"]:
        w(sections["staging"])
        w("")
    w("## 10. Not verified / caveats")
    w("")
    caveats = [
        "Laptop, not the VPS: the load generator, the app, Postgres and Redis compete for the same CPU; there is "
        "no nginx (buffering, rate limits, TLS) and no network latency. VPS numbers will differ in both directions."
        if not remote else "Remote run: resources come only from the server-side sampler, if it was started.",
        "Settings are imported with DEBUG on (the startup guard demands a bucket otherwise) and DEBUG is switched "
        "off before serving: SSL redirect, HSTS and secure cookies are off locally.",
        "Storage is the local disk, not R2: uploads to R2 add network time to every upload and thumbnail.",
        "SMS is a mock with about 300 ms latency; Fast2SMS's real latency and its rate limits were not measured.",
        "Celery beat was not running; only the face-scan queue fed by uploads was exercised.",
        "Selfie search: " + ("NOT exercised (face library missing)." if selfie_no_lib else
                             "generated images only: detection always ran, encoding and matching only on false "
                             "detections; real faces were not exercised (no face fixtures)." if selfie_partial else "real faces from the supplied fixtures."),
        "The selfie gallery's face embeddings are random vectors (cost of matching is realistic, matches are not).",
        "One run, no repetitions: expect ±10–20 % between runs on a laptop.",
        "k6's CSV timestamps have one-second resolution: the RPS columns are approximate.",
        "No nginx: gunicorn closes idle keep-alive connections after 2 s and rejects large bodies by closing "
        "the connection, which shows up as network errors that nginx would absorb.",
    ]
    if smoke:
        caveats.insert(0, "SMOKE RUN: tiny data and short profiles; no capacity conclusion can be drawn.")
    caveats += [line[2:].strip() for line in sections["caveats"].splitlines() if line.startswith("- ")]
    for c in caveats:
        w(f"- {c}")
    return "\n".join(L) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--out")
    parser.add_argument("--notes")
    parser.add_argument("--replace", action="append", default=[], metavar="SCENARIO=RUN_DIR",
                        help="take this scenario from another run folder (noted in the report)")
    parser.add_argument("--extra", action="append", default=[], metavar="TITLE=SCENARIO_DIR",
                        help="add a diagnostic section from another run's scenario folder")
    args = parser.parse_args()
    run_dir = Path(args.run_dir).resolve()
    notes = Path(args.notes).read_text() if args.notes else None
    out = Path(args.out) if args.out else run_dir / "REPORT.md"
    replace = {k: Path(v).resolve() for k, v in (r.split("=", 1) for r in args.replace)}
    extras = [(t, Path(d).resolve()) for t, d in (e.split("=", 1) for e in args.extra)]
    out.write_text(build(run_dir, notes, replace, extras))
    print(f"report: written to {out}")


if __name__ == "__main__":
    main()
