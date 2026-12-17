// Ramp mode: raise the request rate until something breaks, to find the real
// limit. Mixed traffic: 50 % RSVP page, 15 % RSVP answer, 20 % organizer
// dashboard, 15 % health. Start 10 req/s, +10 req/s every 30 s, up to
// RAMP_MAX (default 300) req/s. k6 stops the run when the error rate passes 5 %
// or p95 passes 2 s (after 20 s of data); report.py finds the last 30-second
// step that still met p95 < 1 s and errors < 1 % ("sustainable") and < 2 s / 5 %.
// For the selfie limit use selfie.js with SELFIE_PROFILE=ramp.
import http from 'k6/http';
import exec from 'k6/execution';
import { BASE, SEED, authHeaders, headers, ipFor, login, summary, track, SUMMARY_STATS } from './lib.js';

const MAX = Number(__ENV.RAMP_MAX || 300);
const stages = [];
const STEP = __ENV.RAMP_STEP || '30s';
for (let r = 20; r <= MAX; r += 10) stages.push({ target: r, duration: STEP });
const TOKENS = SEED.rsvp.tokens;
const ORGS = SEED.organizers.slice(0, 20);

export const options = {
  setupTimeout: '120s',
  scenarios: {
    mixed: {
      executor: 'ramping-arrival-rate', startRate: 10, timeUnit: '1s',
      preAllocatedVUs: 200, maxVUs: 1500, stages,
    },
  },
  summaryTrendStats: SUMMARY_STATS,
  thresholds: {
    http_req_failed: [{ threshold: 'rate<0.05', abortOnFail: true, delayAbortEval: '20s' }],
    http_req_duration: [{ threshold: 'p(95)<2000', abortOnFail: true, delayAbortEval: '20s' }],
    'http_req_duration{ep:ramp_rsvp_get}': ['max>=0'],
    'http_req_duration{ep:ramp_rsvp_post}': ['max>=0'],
    'http_req_duration{ep:ramp_dashboard}': ['max>=0'],
    'http_req_duration{ep:ramp_health}': ['max>=0'],
  },
};

export function setup() {
  return ORGS.map((o, i) => ({ ...o, ip: ipFor(300000 + i), access: login(o.mobile, ipFor(300000 + i)) }));
}

export default function (orgs) {
  const n = exec.scenario.iterationInTest;
  const ip = ipFor(2000000 + n);
  const roll = Math.random();
  if (roll < 0.5) {
    track(http.get(`${BASE}/api/respond/${TOKENS[n % TOKENS.length]}/`, {
      headers: headers(ip), tags: { ep: 'ramp_rsvp_get', name: 'GET /api/respond/:t/' } }), 'ramp_rsvp_get');
  } else if (roll < 0.65) {
    track(http.post(`${BASE}/api/respond/${TOKENS[n % TOKENS.length]}/`, JSON.stringify({ response: 'ACCEPTED' }), {
      headers: headers(ip, { 'Content-Type': 'application/json' }),
      tags: { ep: 'ramp_rsvp_post', name: 'POST /api/respond/:t/' } }), 'ramp_rsvp_post');
  } else if (roll < 0.85) {
    const org = orgs[n % orgs.length];
    track(http.get(`${BASE}/api/dashboard/overview/`, {
      headers: authHeaders(org.ip, org.access), tags: { ep: 'ramp_dashboard', name: 'GET /api/dashboard/overview/' } }),
    'ramp_dashboard');
  } else {
    track(http.get(`${BASE}/api/health/`, { headers: headers(ip), tags: { ep: 'ramp_health', name: 'GET /api/health/' } }),
      'ramp_health');
  }
}

export const handleSummary = summary('ramp');
