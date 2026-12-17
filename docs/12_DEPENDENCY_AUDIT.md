# Dependency audit (Phase 5A, 17 December 2026)

Run with `pip-audit -r backend/requirements.txt` and `npm audit` in `frontend/`
(both need network access to the advisory databases). Policy for this phase:
apply **patch and minor** upgrades only; report everything else.
Re-run both before launch and after every dependency change. CI runs them on
every push (`dependency-audit` job, report only).

## Backend (pip-audit): 54 advisories in 3 packages

| Package | Was | Now | Advisories | Status |
|---|---|---|---|---|
| Django | 6.1.2 | **6.1.4** | 9 (fixed in 6.1.3 / 6.1.4) | **Fixed** (patch). |
| djangorestframework | 3.18.0 | **3.18.2** | 3 (Accept parsing cost, upload limit bypass, token proxy delete) | **Fixed** (patch). |
| Pillow | 12.3.0 | **13.0.0** | 42, all fixed only in **13.0.0** | **Upgraded (major) in its own commit.** See below. |

Checked after the two patch upgrades, in a clean virtualenv: 793 tests pass,
no migration drift.

### Pillow 13

Pillow decodes every photo and selfie that users upload, so these advisories
(decoders reading past a buffer, use-after-free in TIFF, filters) matter more
here than in a typical app. The fix is a major version, so it is its own
commit (Phase 5B, first commit) and can be reverted alone.
Verified: the full suite (793 tests) passes on 13.0.0 in a clean virtualenv.
Not verified by me: real uploads of unusual formats and the
`face_recognition`/dlib stack on 13 (the owner tests uploads, face scan and
selfie search locally). **If any fails, pin the latest 12.x patch instead**
(revert this commit; 12.x keeps the advisories listed above).

## Frontend (npm audit): 22 advisories before, 3 after

`npm audit fix` (non-breaking only) changed `package-lock.json` and no entry in
`package.json`. It fixed, among others: **vite** (critical, dev server only),
**zod**, **react-router-dom**, **undici**, **follow-redirects**,
**cross-spawn**, **body-parser**, **qs**, **hono**, **shadcn**'s tree and
`systeminformation`. `tsc`, lint (the same 2 warnings as before) and the Vite
build pass afterwards.

| Remaining | Severity | Why not fixed |
|---|---|---|
| `tar` <= 8.0.1 | high | Only via `@capacitor/cli`. Capacitor is out of scope until after the web launch (CLAUDE.md). Build-time Node tooling, never in the browser bundle. |
| `glob` <= 14.0.5 | moderate | Same path (`@capacitor/cli` -> `rimraf`). |
| `minimatch` 7.0.0 - 11.0.7 | moderate | Same path. |

Revisit with the Android work (Capacitor CLI upgrade).

## What the audit cannot tell us

* Advisories that are not yet published, and system packages on the server
  (OpenSSL, libjpeg, Postgres, Redis, nginx): keep the VPS patched
  (`unattended-upgrades`, see the VPS guide).
* The optional face-search packages (`dlib`, `face_recognition`, `numpy`,
  `opencv-python-headless`) were not part of `requirements.txt` and were not
  audited here. Run `pip-audit -r backend/requirements-face.txt` on the VPS.
