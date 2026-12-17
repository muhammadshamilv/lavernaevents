// Scenario c: photo upload. UPLOAD_ORGS organizers (default 5) each upload
// UPLOAD_PHOTOS generated phone photos (default 100, about 3 MB each) the way the
// gallery page does it (useUploadQueue.ts): 3 uploads at a time, file only, no
// automatic retry. run.sh then waits for the face-scan queue to drain and
// samples the worker's memory (target: < 2 GB).
import http from 'k6/http';
import exec from 'k6/execution';
import { check } from 'k6';
import { Counter } from 'k6/metrics';
import { BASE, RUN_DIR, SEED, authHeaders, ipFor, login, summary, track, SUMMARY_STATS } from './lib.js';

const ORGS = Math.min(Number(__ENV.UPLOAD_ORGS || 5), SEED.upload.length);
const PHOTOS = Number(__ENV.UPLOAD_PHOTOS || 100);
const PARALLEL = 3;
const FILES = SEED.upload_files;
// Each VU keeps two photos in memory (all of them in every VU would be ~40 MB x VUs).
// k6 only lets a VU open files that the first init pass (__VU == 0) opened, so
// that pass opens every photo once.
if (__VU === 0) FILES.forEach((f) => open(`${RUN_DIR}/upload_images/${f}`, 'b'));
const MINE = [0, 1].map((k) => open(`${RUN_DIR}/upload_images/${FILES[(__VU * 2 + k) % FILES.length]}`, 'b'));

const uploaded = new Counter('uploads_ok');
const refused = new Counter('uploads_failed');

export const options = {
  setupTimeout: '120s',
  scenarios: {
    uploads: {
      executor: 'per-vu-iterations',
      vus: ORGS * PARALLEL,
      // The queue hands each of the 3 slots a third of the photos.
      iterations: Math.ceil(PHOTOS / PARALLEL),
      maxDuration: '30m',
    },
  },
  summaryTrendStats: SUMMARY_STATS,
  thresholds: {
    'http_req_duration{ep:upload}': ['max>=0'],
    'http_reqs{ep:upload}': ['count>=0'],
    'http_req_duration{ep:login}': ['max>=0'],
    uploads_failed: ['count<1'],
  },
};

export function setup() {
  return SEED.upload.slice(0, ORGS).map((org, i) => ({ ...org, ip: ipFor(700000 + i), access: login(org.mobile, ipFor(700000 + i)) }));
}

export default function (orgs) {
  const slot = exec.vu.idInTest - 1;
  const org = orgs[Math.floor(slot / PARALLEL) % orgs.length];
  const index = exec.vu.iterationInScenario * PARALLEL + (slot % PARALLEL);
  if (index >= PHOTOS) return;
  const body = { file: http.file(MINE[index % 2], `IMG_${slot}_${index}.jpg`, 'image/jpeg') };
  const res = track(http.post(`${BASE}/api/events/${org.event_id}/gallery/`, body, {
    headers: authHeaders(org.ip, org.access),
    tags: { ep: 'upload', name: 'POST /api/events/:id/gallery/', org: org.mobile.slice(-3) },
    timeout: '300s',
  }), 'upload');
  const ok = check(res, { 'uploaded 201': (r) => r.status === 201 });
  (ok ? uploaded : refused).add(1, { org: org.mobile.slice(-3), status: String(res.status) });
}

export const handleSummary = summary('upload');
