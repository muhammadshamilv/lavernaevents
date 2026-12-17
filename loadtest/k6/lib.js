// Shared helpers for the load-test scenarios (k6). Run through loadtest/run.sh,
// which checks the target with guard.py first and mounts the results folder.
//
// Env: LOADTEST_TARGET (base URL), LOADTEST_ORIGIN (frontend origin for the
// Origin check on cookie writes), LOADTEST_PROXY_SECRET (lets each virtual user
// present its own client IP, exactly like the Cloudflare Pages proxy does),
// LOADTEST_SINGLE_IP=1 (venue Wi-Fi mode: everybody shares one IP),
// LOADTEST_RUN_DIR (results folder with seed.json, as seen by k6),
// LOADTEST_OUT (where this scenario's summary goes).
import http from 'k6/http';
import { Counter } from 'k6/metrics';

export const BASE = (__ENV.LOADTEST_TARGET || 'http://127.0.0.1:18000').replace(/\/+$/, '');
export const ORIGIN = __ENV.LOADTEST_ORIGIN || 'http://localhost:5173';
export const RUN_DIR = __ENV.LOADTEST_RUN_DIR || '/results';
export const OUT = __ENV.LOADTEST_OUT || RUN_DIR;
export const SEED = JSON.parse(open(`${RUN_DIR}/seed.json`));
const SECRET = __ENV.LOADTEST_PROXY_SECRET || '';
const SINGLE_IP = __ENV.LOADTEST_SINGLE_IP === '1';

// 4xx/5xx/network errors, tagged with endpoint, status and the API's error key.
export const appErrors = new Counter('app_errors');
export const serverErrors = new Counter('server_errors');

// A stable fake client IP for "person number n" (10.x.y.z; not routable).
export function ipFor(n) {
  if (SINGLE_IP) return '10.0.0.1';
  const v = (n % 16000000) + 1;
  return `10.${(v >> 16) & 255}.${(v >> 8) & 255}.${v & 255}`;
}

export function headers(ip, extra = {}) {
  const h = { Origin: ORIGIN, Referer: `${ORIGIN}/`, ...extra };
  if (SECRET) {
    h['X-Proxy-Secret'] = SECRET;
    h['X-Client-IP'] = ip;
  }
  return h;
}

export function authHeaders(ip, access, extra = {}) {
  return headers(ip, { Cookie: `access_token=${access}`, ...extra });
}

function reasonOf(res) {
  if (!res || res.status === 0) return (res && res.error_code) ? `network_${res.error_code}` : 'network';
  try {
    const body = res.json();
    const keys = body && body.errors ? Object.keys(body.errors) : [];
    const msg = (body && (body.message || body.detail)) || '';
    return `${keys.join('+') || '-'}:${String(msg).slice(0, 60)}`;
  } catch (e) {
    return 'non_json';
  }
}

// Record any error response; returns the response.
export function track(res, ep) {
  if (res.status === 0 || res.status >= 400) {
    appErrors.add(1, { ep, status: String(res.status), reason: reasonOf(res) });
  }
  if (res.status === 0 || res.status >= 500) serverErrors.add(1, { ep, status: String(res.status) });
  return res;
}

export function login(mobile, ip) {
  const res = track(
    http.post(`${BASE}/api/auth/login/`, JSON.stringify({ mobile_number: mobile, password: SEED.password }), {
      headers: headers(ip, { 'Content-Type': 'application/json' }),
      tags: { ep: 'login', name: 'POST /api/auth/login/' },
    }),
    'login',
  );
  const cookie = res.cookies && res.cookies.access_token && res.cookies.access_token[0];
  return cookie ? cookie.value : null;
}

// Per-endpoint percentiles appear in summary.json only for metrics that have a
// threshold, so every endpoint gets a "report only" one (always true) unless
// the scenario sets a real target for it.
export function reportOnly(eps) {
  const t = {};
  for (const ep of eps) t[`http_req_duration{ep:${ep}}`] = ['max>=0'];
  for (const ep of eps) t[`http_reqs{ep:${ep}}`] = ['count>=0'];
  return t;
}

export function summary(name) {
  return (data) => {
    const m = data.metrics;
    const dur = m.http_req_duration ? m.http_req_duration.values : {};
    const line = `${name}: ${m.http_reqs ? m.http_reqs.values.count : 0} requests, ` +
      `failed ${m.http_req_failed ? (m.http_req_failed.values.rate * 100).toFixed(2) : 0}%, ` +
      `p95 ${dur['p(95)'] ? dur['p(95)'].toFixed(0) : '-'} ms\n`;
    return { [`${OUT}/summary.json`]: JSON.stringify(data, null, 1), stdout: line };
  };
}

export const SUMMARY_STATS = ['avg', 'min', 'med', 'max', 'p(50)', 'p(90)', 'p(95)', 'p(99)', 'count'];
