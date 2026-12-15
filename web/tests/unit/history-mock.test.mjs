// MOCK-MODE unit tests of the history calls. The list is built from the recorded sample
// results in web/mock/ (real backend output); a "deletion" is simulated in this page
// session only and nothing is sent to any server.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

globalThis.location = { search: '?mode=mock' };
const { listResults, deleteResult, getResults, getReport, historyProblems, ApiError } = await import('../../js/api.js');

const mockDir = path.join(path.dirname(fileURLToPath(import.meta.url)), '../../mock');
const requested = [];
globalThis.fetch = async (url) => {
  requested.push(String(url));
  const u = new URL(url);
  assert.equal(u.protocol, 'file:', `mock mode must not use the network: ${url}`);
  const file = path.join(mockDir, path.basename(u.pathname));
  const body = readFileSync(file, 'utf8');
  return new Response(body, { status: 200 });
};

test('mock list: built from the recorded results, labelled mock, valid against the agreed item shape', async () => {
  const res = await listResults();
  assert.equal(res.origin, 'mock');
  assert.equal(res.items.length, res.total);
  assert.ok(res.total >= 3);
  assert.deepEqual(historyProblems({ items: res.items, total: res.total, limit: res.limit, offset: res.offset }), []);
  for (const item of res.items) assert.equal(item.expires_at, null, 'recordings have no expiry');
  const recorded = JSON.parse(readFileSync(path.join(mockDir, 'mock-dmesg.json'), 'utf8'));
  const item = res.items.find((i) => i.analysis_id === recorded.analysis_id);
  assert.equal(item.total_entries, recorded.total_entries);
  assert.deepEqual(item.severity_counts, recorded.severity_counts);
  assert.equal(item.finding_count, recorded.finding_count);
});

test('mock list: limit and offset page through the samples', async () => {
  const all = await listResults();
  const first = await listResults({ limit: 2, offset: 0 });
  const second = await listResults({ limit: 2, offset: 2 });
  assert.equal(first.items.length, 2);
  assert.equal(first.total, all.total);
  assert.deepEqual([...first.items, ...second.items].map((i) => i.analysis_id), all.items.slice(0, first.items.length + second.items.length).map((i) => i.analysis_id));
  const past = await listResults({ limit: 2, offset: 100 });
  assert.deepEqual(past.items, []);
  assert.equal(past.total, all.total);
});

test('mock delete: simulated only, hides the sample everywhere, repeat is a 404', async () => {
  const before = await listResults();
  const target = before.items[0].analysis_id;
  const res = await deleteResult(target);
  assert.deepEqual(res, { origin: 'mock', simulated: true });

  const after = await listResults();
  assert.equal(after.total, before.total - 1);
  assert.ok(!after.items.some((i) => i.analysis_id === target));
  await assert.rejects(getResults(target), (e) => e.status === 404 && e.code === 'not_found');
  await assert.rejects(getReport(target), (e) => e.status === 404);
  await assert.rejects(deleteResult(target), (e) => e instanceof ApiError && e.status === 404);
  assert.ok(requested.every((u) => u.startsWith('file:')), 'nothing left the machine');
});

test('mock delete: an unknown id is a 404 and changes nothing', async () => {
  const before = await listResults();
  await assert.rejects(deleteResult('0'.repeat(32)), (e) => e.status === 404 && e.code === 'not_found');
  assert.equal((await listResults()).total, before.total);
});
