// Scenario d: bulk SMS send to 500 guests (SMS mocked), batch by batch like
// useNotificationQueries.ts: batch_size 10, follow next_after_id, stop on the
// first error (the page then shows "Sending was interrupted"), no retry.
// "single": one organizer, one loop. "double": another organizer starts the
// same send twice at once (two tabs / double click).
// Duplicates and quota are checked afterwards from the database and the mock
// log by verify.py: one SMS per guest, quota used == SMS sent.
import http from 'k6/http';
import exec from 'k6/execution';
import { Counter } from 'k6/metrics';
import { BASE, SEED, authHeaders, ipFor, login, summary, track, SUMMARY_STATS } from './lib.js';

const batches = new Counter('bulk_batches');
const sent = new Counter('bulk_sent');
const failed = new Counter('bulk_failed');
const skipped = new Counter('bulk_skipped');
const interrupted = new Counter('bulk_interrupted');

export const options = {
  setupTimeout: '60s',
  scenarios: {
    single: { executor: 'per-vu-iterations', exec: 'single', vus: 1, iterations: 1, maxDuration: '20m' },
    double: { executor: 'per-vu-iterations', exec: 'double', vus: 2, iterations: 1, maxDuration: '20m' },
  },
  summaryTrendStats: SUMMARY_STATS,
  thresholds: {
    'http_req_duration{ep:bulk_batch}': ['max>=0'],
    'http_reqs{ep:bulk_batch}': ['count>=0'],
    'bulk_interrupted{run:single}': ['count<1'],
    'bulk_interrupted{run:double}': ['count>=0'],
    'bulk_sent{run:single}': ['count>=0'],
    'bulk_sent{run:double}': ['count>=0'],
  },
};

export function setup() {
  const out = {};
  for (const [key, run] of Object.entries(SEED.bulk)) {
    const ip = ipFor(800000 + (key === 'single' ? 1 : 2));
    out[key] = { ...run, ip, access: login(run.mobile, ip) };
  }
  return out;
}

function loop(run, tag) {
  let afterId = 0;
  for (let i = 0; i < 1000; i++) {
    const res = track(http.post(`${BASE}/api/events/${run.event_id}/send-invitations/bulk/`, JSON.stringify({
      channel: 'SMS', select_all: true, skip_already_sent: true, after_id: afterId, batch_size: 10,
    }), {
      headers: authHeaders(run.ip, run.access, { 'Content-Type': 'application/json' }),
      tags: { ep: 'bulk_batch', name: 'POST /api/events/:id/send-invitations/bulk/', run: tag },
      timeout: '120s',
    }), 'bulk_batch');
    batches.add(1, { run: tag });
    if (res.status !== 200) {
      interrupted.add(1, { run: tag, status: String(res.status) });
      console.warn(`bulk ${tag} vu${exec.vu.idInTest}: stopped after ${i} batches with HTTP ${res.status}`);
      return;
    }
    const data = res.json().data;
    sent.add(data.sent || 0, { run: tag });
    failed.add(data.failed || 0, { run: tag });
    skipped.add(data.skipped || 0, { run: tag });
    if (data.stopped || !data.has_more || data.next_after_id === null) return;
    afterId = data.next_after_id;
  }
}

export function single(runs) { loop(runs.single, 'single'); }
export function double(runs) { loop(runs.double, 'double'); }

export const handleSummary = summary('bulk_send');
