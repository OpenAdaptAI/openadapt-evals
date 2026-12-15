#!/usr/bin/env node
// TypeScript fleet worker using the real @openadapt/wrap SDK (origin/main, #2906).
// Runs alongside Python openadapt workers against the exact same RemoteWorkLease server
// and target web app, verifying cross-language HMAC item-key parity and fencing tokens.

const wrapTsModule = process.env.OPENADAPT_WRAP_TS || '@openadapt/wrap';
const { RemoteWorkLease, LeaseUnavailable } = await import(wrapTsModule);

const args = JSON.parse(process.argv[2]);
const { workerId, appName, appUrl, leaseUrl, hmacKey, wrapped, items, crashOnRef, crashFirst } = args;

const lease = wrapped
  ? new RemoteWorkLease(leaseUrl, { workerId, ttlMs: 2500, hmacKey })
  : null;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const results = [];

for (const item of items) {
  const t0 = Date.now();
  if (!wrapped) {
    // Unwrapped: check worklist page text, see item not yet listed, fill & POST
    const listRes = await fetch(`${appUrl}/items`);
    const listText = await listRes.text();
    if (listText.includes(item.ref)) {
      results.push({ ref: item.ref, worker: workerId, lang: 'ts', action: 'skipped_visible', ms: Date.now() - t0 });
      continue;
    }
    // Realistic UI fill time before clicking Save
    await sleep(180 + Math.floor(Math.random() * 120));
    if (crashOnRef && crashOnRef === item.ref) {
      process.exit(137);
    }
    const postRes = await fetch(`${appUrl}/items`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ ref: item.ref, title: item.title, worker: workerId }),
    });
    results.push({ ref: item.ref, worker: workerId, lang: 'ts', action: 'saved', status: postRes.status, ms: Date.now() - t0 });
    continue;
  }

  // Wrapped: RemoteWorkLease (HMAC-blinded key, atomic claim + fencing + commit)
  let claim;
  try {
    claim = await lease.claim(appName, item.ref);
  } catch (err) {
    if (err instanceof LeaseUnavailable) {
      results.push({ ref: item.ref, worker: workerId, lang: 'ts', action: 'lease_unavailable', ms: Date.now() - t0 });
      continue;
    }
    throw err;
  }
  const granted = claim.decision === 'GRANTED' || claim.decision === 'TAKEOVER';
  if (!granted) {
    results.push({
      ref: item.ref,
      worker: workerId,
      lang: 'ts',
      action: `not_granted:${claim.decision}`,
      ms: Date.now() - t0,
    });
    continue;
  }

  // Simulate UI fill work while holding lease
  await sleep(180 + Math.floor(Math.random() * 120));
  if (crashFirst || (crashOnRef && crashOnRef === item.ref)) {
    // Simulate hard SIGKILL mid-form BEFORE submit! Lease expires cleanly and another worker takes over!
    process.exit(137);
  }

  // Re-check lease / reserve before submit
  try {
    await lease.heartbeat(claim);
  } catch {
    results.push({ ref: item.ref, worker: workerId, lang: 'ts', action: 'lost_fence', ms: Date.now() - t0 });
    continue;
  }

  const postRes = await fetch(`${appUrl}/items`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ ref: item.ref, title: item.title, worker: workerId, fence: claim.fence }),
  });
  if (postRes.ok) {
    await lease.commit(claim, 'committed');
    results.push({
      ref: item.ref,
      worker: workerId,
      lang: 'ts',
      action: 'committed',
      fence: claim.fence,
      ms: Date.now() - t0,
    });
  } else {
    await lease.markUncertain(claim, 'uncertain_http');
    results.push({ ref: item.ref, worker: workerId, lang: 'ts', action: 'uncertain', ms: Date.now() - t0 });
  }
}

process.stdout.write(JSON.stringify({ worker: workerId, lang: 'ts', results }) + '\n');
