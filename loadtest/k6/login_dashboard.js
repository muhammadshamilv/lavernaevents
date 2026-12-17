// Scenario e: LOGIN_VUS organizers (default 100) log in within 30 s and then
// browse their dashboards for 3 minutes (think time 2-5 s between pages).
// Target: p95 < 500 ms for every dashboard endpoint; login p95 < 1.5 s
// (PBKDF2 at Django's default is kept: about 0.4 s of CPU per login, report B7).
import http from 'k6/http';
import exec from 'k6/execution';
import { check, sleep } from 'k6';
import { BASE, SEED, authHeaders, ipFor, login, summary, track, SUMMARY_STATS } from './lib.js';

const VUS = Math.min(Number(__ENV.LOGIN_VUS || 100), SEED.organizers.length);
const EPS = ['login', 'me', 'overview', 'invitation_overview', 'event_dashboard', 'event_charts'];

const thresholds = { http_req_failed: ['rate<0.01'], http_req_duration: ['p(95)<500'] };
for (const ep of EPS) {
  thresholds[`http_req_duration{ep:${ep}}`] = [ep === 'login' ? 'p(95)<1500' : 'p(95)<500'];
  thresholds[`http_reqs{ep:${ep}}`] = ['count>=0'];
}

export const options = {
  scenarios: {
    organizers: {
      executor: 'ramping-vus',
      startVUs: 0,
      stages: [{ target: VUS, duration: __ENV.LOGIN_RAMP || '30s' }, { target: VUS, duration: __ENV.LOGIN_STEADY || '3m' }],
      gracefulRampDown: '10s',
    },
  },
  summaryTrendStats: SUMMARY_STATS,
  thresholds,
};

let session = null; // per VU

function page(path, ep, org) {
  return track(http.get(`${BASE}${path}`, {
    headers: authHeaders(org.ip, session), tags: { ep, name: `GET ${path.replace(/\d+/g, ':id')}` },
  }), ep);
}

export default function () {
  const n = exec.vu.idInTest - 1;
  const org = { ...SEED.organizers[n % SEED.organizers.length], ip: ipFor(600000 + n) };
  if (!session) {
    session = login(org.mobile, org.ip);
    if (!check(session, { 'logged in': (s) => !!s })) { sleep(5); return; }
  }
  page('/api/auth/me/', 'me', org);
  page('/api/dashboard/overview/', 'overview', org);
  sleep(1 + Math.random() * 2);
  page('/api/dashboard/invitation-overview/', 'invitation_overview', org);
  sleep(1 + Math.random() * 2);
  page(`/api/dashboard/events/${org.event_id}/dashboard/`, 'event_dashboard', org);
  page(`/api/dashboard/events/${org.event_id}/dashboard/charts/`, 'event_charts', org);
  sleep(2 + Math.random() * 3);
}

export const handleSummary = summary('login_dashboard');
