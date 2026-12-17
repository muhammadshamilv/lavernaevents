// Scenario a: RSVP burst. Guests open their invitation link and answer.
// Target: error rate < 1 %, p95 < 1 s (page and answer).
//
// RSVP_PROFILE=spec  (default) about 490 guests in 8 minutes, peak 120/min.
// RSVP_PROFILE=smoke 30 seconds (kit check only).
// RSVP_PROFILE=venue 100 guests in 2 minutes, all from ONE IP (venue Wi-Fi);
//                    run with LOADTEST_SINGLE_IP=1.
import http from 'k6/http';
import exec from 'k6/execution';
import { check, sleep } from 'k6';
import { BASE, SEED, headers, ipFor, reportOnly, summary, track, SUMMARY_STATS } from './lib.js';

const PROFILE = __ENV.RSVP_PROFILE || 'spec';
const TOKENS = SEED.rsvp.tokens;

const STAGES = {
  spec: [
    { target: 20, duration: '2m' },
    { target: 120, duration: '1m' },
    { target: 120, duration: '2m' },
    { target: 20, duration: '2m' },
    { target: 20, duration: '1m' },
  ],
  smoke: [{ target: 30, duration: '30s' }],
  venue: [
    { target: 50, duration: '1m' },
    { target: 50, duration: '1m' },
  ],
};

export const options = {
  scenarios: {
    guests: {
      executor: 'ramping-arrival-rate',
      startRate: 5,
      timeUnit: '1m',
      preAllocatedVUs: 100,
      maxVUs: 400,
      stages: STAGES[PROFILE],
    },
  },
  summaryTrendStats: SUMMARY_STATS,
  thresholds: {
    ...reportOnly(['rsvp_calendar']),
    http_req_failed: ['rate<0.01'],
    'http_req_duration{ep:rsvp_get}': ['p(95)<1000'],
    'http_req_duration{ep:rsvp_post}': ['p(95)<1000'],
    'http_reqs{ep:rsvp_get}': ['count>=0'],
    'http_reqs{ep:rsvp_post}': ['count>=0'],
  },
};

export default function () {
  const n = exec.scenario.iterationInTest;
  const token = TOKENS[n % TOKENS.length];
  const ip = ipFor(1000 + n);
  const url = `${BASE}/api/respond/${token}/`;

  const page = track(http.get(url, { headers: headers(ip), tags: { ep: 'rsvp_get', name: 'GET /api/respond/:t/' } }), 'rsvp_get');
  check(page, { 'page 200': (r) => r.status === 200 });
  sleep(3 + Math.random() * 5); // reading the invitation

  const roll = Math.random();
  const answer = roll < 0.6 ? { response: 'ACCEPTED' }
    : roll < 0.85 ? { response: 'REJECTED', reason: 'Travelling that week' } : { response: 'MAYBE' };
  const res = track(http.post(url, JSON.stringify(answer), {
    headers: headers(ip, { 'Content-Type': 'application/json' }),
    tags: { ep: 'rsvp_post', name: 'POST /api/respond/:t/' },
  }), 'rsvp_post');
  check(res, { 'answer 200': (r) => r.status === 200 });

  if (Math.random() < 0.2) {
    sleep(1);
    track(http.get(`${BASE}/api/respond/${token}/calendar/`, {
      headers: headers(ip), tags: { ep: 'rsvp_calendar', name: 'GET /api/respond/:t/calendar/' },
    }), 'rsvp_calendar');
  }
}

export const handleSummary = summary(`rsvp(${PROFILE})`);
