// Scenario b: selfie search, 10 then 20 guests searching at the same time,
// while a probe measures ordinary requests (health + RSVP page) in parallel.
// Targets: no 5xx, selfie p95 < 10 s, probe p95 < 1 s.
//
// Without face photos in loadtest/fixtures/faces/ the selfies are generated
// images with no face: the server runs face DETECTION and answers 400
// "no_face_detected" (counted as expected here, and reported as such), but
// face ENCODING and MATCHING are not exercised.
//
// SELFIE_PROFILE=spec (default) | smoke (20 s, kit check) | ramp (1 -> 40 concurrent, +5 every 30 s,
// stops when p95 > 20 s or any 5xx: the selfie concurrency limit).
// LOADTEST_SINGLE_IP=1 gives the venue Wi-Fi variant (selfie throttle per IP).
//
// Selfie-pool mode (run.sh LOADTEST_SELFIE_POOL=1, through nginx like the deploy kit):
// SELFIE_BUSY_EXPECTED=1  nginx's own 503 "busy" (JSON errors.selfie = ["busy"]) is counted as
//                         selfie_busy, not as a server error, and is checked for Retry-After: 30.
//                         Latency targets then use selfie_admitted (answers from the pool only).
// SELFIE_BIG=1            adds scenario "big": camera-sized selfies just under 8 MiB (seed
//                         --big-selfies), alternating 1 and 3 files per request, retried on busy.
import http from 'k6/http';
import exec from 'k6/execution';
import { check, sleep } from 'k6';
import { Counter, Trend } from 'k6/metrics';
import { BASE, RUN_DIR, SEED, headers, ipFor, reportOnly, summary, track, SUMMARY_STATS } from './lib.js';

const PROFILE = __ENV.SELFIE_PROFILE || 'spec';
const QR = SEED.selfie.qr_token;
const HAS_FACES = SEED.selfie.face_fixtures > 0;
const SELFIES = SEED.selfie.files.map((f) => open(`${RUN_DIR}/selfies/${f}`, 'b'));
const TOKENS = SEED.rsvp.tokens;
// Generated selfies have no face, so 400 no_face_detected is the expected answer.
const BUSY_OK = __ENV.SELFIE_BUSY_EXPECTED === '1';
const BIG = __ENV.SELFIE_BIG === '1';
const selfieStatuses = (HAS_FACES ? [200] : [200, 400]).concat(BUSY_OK ? [503] : []);
const selfieExpected = http.expectedStatuses(...selfieStatuses);
const BIG_NAMES = BIG ? (SEED.selfie.big_files || []) : [];
const BIG_FILES = BIG_NAMES.map((f) => open(`${RUN_DIR}/selfies/${f}`, 'b'));
const selfieBusy = new Counter('selfie_busy');
const selfieBusyBad = new Counter('selfie_busy_malformed');
const selfieAdmitted = new Trend('selfie_admitted', true);
const bigAnswered = new Counter('selfie_big_answered');
const bigGaveUp = new Counter('selfie_big_gave_up');
const LATENCY = BUSY_OK ? 'selfie_admitted' : 'http_req_duration{ep:selfie}';

const SPEC = {
  selfie10: { executor: 'constant-vus', exec: 'selfie', vus: 10, duration: '3m' },
  selfie20: { executor: 'constant-vus', exec: 'selfie', vus: 20, duration: '3m', startTime: '3m30s' },
  probe: { executor: 'constant-arrival-rate', exec: 'probe', rate: 5, timeUnit: '1s', duration: '7m',
    preAllocatedVUs: 20, maxVUs: 100 },
};
const SMOKE = {
  selfie10: { executor: 'constant-vus', exec: 'selfie', vus: 2, duration: '20s' },
  probe: { executor: 'constant-arrival-rate', exec: 'probe', rate: 2, timeUnit: '1s', duration: '25s',
    preAllocatedVUs: 5, maxVUs: 20 },
};
const RAMP = {
  selfieRamp: { executor: 'ramping-vus', exec: 'selfie', startVUs: 1, stages: [
    { target: 5, duration: '30s' }, { target: 10, duration: '30s' }, { target: 15, duration: '30s' },
    { target: 20, duration: '30s' }, { target: 25, duration: '30s' }, { target: 30, duration: '30s' },
    { target: 35, duration: '30s' }, { target: 40, duration: '30s' }, { target: 40, duration: '30s' },
  ] },
  probe: { executor: 'constant-arrival-rate', exec: 'probe', rate: 5, timeUnit: '1s', duration: '4m30s',
    preAllocatedVUs: 20, maxVUs: 100 },
};

const BIG_SCENARIO = { big: { executor: 'per-vu-iterations', exec: 'big', vus: 2, iterations: 3,
  startTime: PROFILE === 'smoke' ? '2s' : '30s', maxDuration: '6m' } };
const BASE_SCENARIOS = PROFILE === 'ramp' ? RAMP : PROFILE === 'smoke' ? SMOKE : SPEC;

export const options = {
  scenarios: BIG && BIG_FILES.length ? { ...BASE_SCENARIOS, ...BIG_SCENARIO } : BASE_SCENARIOS,
  summaryTrendStats: SUMMARY_STATS,
  thresholds: {
    ...reportOnly(['scan_get', 'probe_health', 'probe_rsvp']),
    server_errors: PROFILE === 'ramp' ? [{ threshold: 'count<1', abortOnFail: true }] : ['count<1'],
    [LATENCY]: PROFILE === 'ramp'
      ? [{ threshold: 'p(95)<20000', abortOnFail: true, delayAbortEval: '20s' }] : ['p(95)<10000'],
    ...(PROFILE !== 'ramp' ? { [BUSY_OK ? 'selfie_admitted{scenario:selfie10}'
      : 'http_req_duration{ep:selfie,scenario:selfie10}']: ['p(95)<10000'] } : {}),
    ...(PROFILE === 'spec' ? { [BUSY_OK ? 'selfie_admitted{scenario:selfie20}'
      : 'http_req_duration{ep:selfie,scenario:selfie20}']: ['p(95)<10000'] } : {}),
    ...(BUSY_OK ? { selfie_busy: ['count>=0'], selfie_busy_malformed: ['count<1'],
      'http_req_duration{ep:selfie}': ['max>=0'], 'selfie_admitted{scenario:selfieRamp}': ['max>=0'] } : {}),
    ...(BIG && BIG_FILES.length ? { 'http_req_duration{ep:selfie_big}': ['max>=0'], 'http_reqs{ep:selfie_big}': ['count>=0'],
      selfie_big_answered: ['count>=0'], selfie_big_gave_up: ['count>=0'] } : {}),
    'http_req_duration{scenario:probe}': ['p(95)<1000'],
    'http_reqs{ep:selfie}': ['count>=0'],
  },
};

export function selfie() {
  const n = exec.scenario.iterationInTest + 100000 * (exec.scenario.name === 'selfie20' ? 1 : 0);
  const ip = ipFor(500000 + n);
  track(http.get(`${BASE}/api/qr/${QR}/`, { headers: headers(ip), tags: { ep: 'scan_get', name: 'GET /api/qr/:t/' } }),
    'scan_get');
  const body = { consent: 'true', selfie: http.file(SELFIES[n % SELFIES.length], 'selfie.jpg', 'image/jpeg') };
  const res = http.post(`${BASE}/api/qr/${QR}/selfie/`, body, {
    headers: headers(ip), tags: { ep: 'selfie', name: 'POST /api/qr/:t/selfie/' },
    responseCallback: selfieExpected, timeout: '120s',
  });
  if (!countBusy(res, 'selfie')) {
    track(res, 'selfie');
    if (BUSY_OK) selfieAdmitted.add(res.timings.duration);
    check(res, {
      'selfie answered': (r) => r.status === 200 || (!HAS_FACES && r.status === 400),
    });
  }
  sleep(1 + Math.random() * 2);
}

// nginx's own "busy" 503 (limit_conn / limit_req in the selfie location): true when counted.
function isBusy(res) {
  if (!BUSY_OK || res.status !== 503) return false;
  try {
    const b = res.json();
    return !!(b && b.errors && Array.isArray(b.errors.selfie) && b.errors.selfie[0] === 'busy');
  } catch (e) {
    return false;
  }
}

function countBusy(res, ep) {
  if (!isBusy(res)) return false;
  selfieBusy.add(1, { ep });
  const ok = res.headers['Retry-After'] === '30'
    && String(res.headers['Content-Type'] || '').indexOf('application/json') === 0;
  if (!ok) selfieBusyBad.add(1, { ep });
  check(res, { 'busy 503 has Retry-After 30 and JSON': () => ok });
  return true;
}

// Multipart body with the "selfie" field repeated (k6's object form cannot repeat a field).
function bytesOf(str) {
  const out = new Uint8Array(str.length);
  for (let i = 0; i < str.length; i++) out[i] = str.charCodeAt(i) & 255;
  return out;
}

function multipart(files) {
  const boundary = `----laverna-loadtest-${Math.floor(Math.random() * 1e12)}`;
  const parts = [bytesOf(`--${boundary}\r\nContent-Disposition: form-data; name="consent"\r\n\r\ntrue\r\n`)];
  files.forEach((data, i) => {
    parts.push(bytesOf(`--${boundary}\r\nContent-Disposition: form-data; name="selfie"; filename="camera-${i}.jpg"\r\n`
      + 'Content-Type: image/jpeg\r\n\r\n'));
    parts.push(new Uint8Array(data));
    parts.push(bytesOf('\r\n'));
  });
  parts.push(bytesOf(`--${boundary}--\r\n`));
  const total = parts.reduce((n, p) => n + p.length, 0);
  const body = new Uint8Array(total);
  let at = 0;
  for (const p of parts) { body.set(p, at); at += p.length; }
  return { body: body.buffer, type: `multipart/form-data; boundary=${boundary}` };
}

// Camera-sized selfies (selfie-pool memory check): 1 file, then 3 files, retried while busy.
export function big() {
  const n = exec.scenario.iterationInTest;
  const ip = ipFor(700000 + n);
  const count = n % 2 === 0 ? 1 : 3;
  const files = [];
  for (let i = 0; i < count; i++) files.push(BIG_FILES[(n + i) % BIG_FILES.length]);
  const mp = multipart(files);
  for (let attempt = 0; attempt < 12; attempt++) {
    const res = http.post(`${BASE}/api/qr/${QR}/selfie/`, mp.body, {
      headers: headers(ip, { 'Content-Type': mp.type }),
      tags: { ep: 'selfie_big', name: `POST /api/qr/:t/selfie/ (${count} x ~8 MB)`, files: String(count) },
      responseCallback: selfieExpected, timeout: '120s',
    });
    if (countBusy(res, 'selfie_big')) { sleep(5); continue; }
    track(res, 'selfie_big');
    check(res, { 'big selfie answered': (r) => r.status === 200 || (!HAS_FACES && r.status === 400) });
    bigAnswered.add(1, { files: String(count), status: String(res.status) });
    sleep(2);
    return;
  }
  bigGaveUp.add(1);
}

export function probe() {
  const n = exec.scenario.iterationInTest;
  const ip = ipFor(900000 + n);
  if (n % 2 === 0) {
    track(http.get(`${BASE}/api/health/`, { headers: headers(ip), tags: { ep: 'probe_health', name: 'GET /api/health/' } }),
      'probe_health');
  } else {
    track(http.get(`${BASE}/api/respond/${TOKENS[n % TOKENS.length]}/`, {
      headers: headers(ip), tags: { ep: 'probe_rsvp', name: 'GET /api/respond/:t/' },
    }), 'probe_rsvp');
  }
}

export const handleSummary = summary(`selfie(${PROFILE})`);
