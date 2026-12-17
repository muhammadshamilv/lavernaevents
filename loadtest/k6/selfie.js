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
import http from 'k6/http';
import exec from 'k6/execution';
import { check, sleep } from 'k6';
import { BASE, RUN_DIR, SEED, headers, ipFor, reportOnly, summary, track, SUMMARY_STATS } from './lib.js';

const PROFILE = __ENV.SELFIE_PROFILE || 'spec';
const QR = SEED.selfie.qr_token;
const HAS_FACES = SEED.selfie.face_fixtures > 0;
const SELFIES = SEED.selfie.files.map((f) => open(`${RUN_DIR}/selfies/${f}`, 'b'));
const TOKENS = SEED.rsvp.tokens;
// Generated selfies have no face, so 400 no_face_detected is the expected answer.
const selfieExpected = HAS_FACES ? http.expectedStatuses(200) : http.expectedStatuses(200, 400);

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

export const options = {
  scenarios: PROFILE === 'ramp' ? RAMP : PROFILE === 'smoke' ? SMOKE : SPEC,
  summaryTrendStats: SUMMARY_STATS,
  thresholds: {
    ...reportOnly(['scan_get', 'probe_health', 'probe_rsvp']),
    server_errors: PROFILE === 'ramp' ? [{ threshold: 'count<1', abortOnFail: true }] : ['count<1'],
    'http_req_duration{ep:selfie}': PROFILE === 'ramp'
      ? [{ threshold: 'p(95)<20000', abortOnFail: true, delayAbortEval: '20s' }] : ['p(95)<10000'],
    ...(PROFILE !== 'ramp' ? { 'http_req_duration{ep:selfie,scenario:selfie10}': ['p(95)<10000'] } : {}),
    ...(PROFILE === 'spec' ? { 'http_req_duration{ep:selfie,scenario:selfie20}': ['p(95)<10000'] } : {}),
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
  const res = track(http.post(`${BASE}/api/qr/${QR}/selfie/`, body, {
    headers: headers(ip), tags: { ep: 'selfie', name: 'POST /api/qr/:t/selfie/' },
    responseCallback: selfieExpected, timeout: '120s',
  }), 'selfie');
  check(res, {
    'selfie answered': (r) => r.status === 200 || (!HAS_FACES && r.status === 400),
  });
  sleep(1 + Math.random() * 2);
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
