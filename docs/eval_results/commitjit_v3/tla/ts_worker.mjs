#!/usr/bin/env node
// TypeScript CommitJIT worker: real @openadapt/wrap RemoteWorkLease, driven step by step by trace_harness.py.
const wrapTsModule = process.env.OPENADAPT_WRAP_TS || '@openadapt/wrap'
const { RemoteWorkLease } = await import(wrapTsModule)
import readline from 'node:readline'

const cfg = JSON.parse(process.argv[2])
const lease = new RemoteWorkLease(cfg.leaseUrl, { workerId: cfg.workerId, ttlMs: 1000, hmacKey: cfg.hmacKey })
const { app, ref, appUrl } = cfg
let claim = null
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const out = (o) => process.stdout.write(JSON.stringify(o) + '\n')
const present = async () => {
  const r = await fetch(`${appUrl}/items?ref=${encodeURIComponent(ref)}`)
  return Boolean((await r.json()).present)
}

const rl = readline.createInterface({ input: process.stdin })
const lines = rl[Symbol.asyncIterator]()
while (true) {
  const { value, done } = await lines.next()
  if (done) break
  const cmd = JSON.parse(value)
  if (cmd.cmd === 'claim') {
    claim = await lease.claim(app, ref)
    out({ ev: 'claimed', decision: claim.decision, fence: claim.fence })
  } else if (cmd.cmd === 'reserve') {
    if (!(await lease.heartbeat(claim))) out({ ev: 'fenced', at: 'heartbeat' })
    else if (!(await lease.markUncertain(claim, 'about_to_submit'))) out({ ev: 'fenced', at: 'uncertain' })
    else out({ ev: 'reserved' })
  } else if (cmd.cmd === 'submit') {
    let st = 0
    try {
      const r = await fetch(`${appUrl}/items`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ ref, worker: cfg.workerId, fence: claim.fence }),
      })
      st = r.status
    } catch { st = 0 }
    out({ ev: 'submitted', status: st })
  } else if (cmd.cmd === 'settle') {
    const deadline = Date.now() + (cmd.budget_s ?? 0.6) * 1000
    let seen = false
    while (Date.now() < deadline) {
      if (await present()) { seen = true; break }
      await sleep(50)
    }
    if (!seen) out({ ev: 'escalated' })
    else {
      if (cmd.pause_before_commit) { out({ ev: 'visible_seen' }); await lines.next() }
      out({ ev: 'committed', ok: await lease.commit(claim, 'verified') })
    }
  } else if (cmd.cmd === 'reconcile') {
    if (await present()) {
      const k = lease.wireKey(app, ref)
      const r = await fetch(cfg.leaseUrl + '/api/v1/leases/resolve', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ ...k, holder: cfg.workerId, committed: true, note: 'readback' }),
      })
      out({ ev: 'reconciled', status: r.status })
    } else out({ ev: 'readback_absent' })
  } else if (cmd.cmd === 'quit') break
}
process.exit(0)
