# Reproduce the Flow 4.2.0 local evidence

This set uses the exact published `openadapt-flow` 4.2.0 wheel and the exact
release-tagged source at `7aa9bcf9b96fc2c5698d556f3cfb0fdce568b98a`
(tag `openadapt-flow-v4.2.0` in the OpenAdapt monorepo, package directory
`packages/flow`). It uses the synthetic MockMed fixture, loopback network
traffic, and a local headless Chromium browser. It uses no paid service and no
customer data.

## Artifacts

| Artifact | SHA-256 |
|---|---|
| `openadapt_flow-4.2.0-py3-none-any.whl` | `fdd6636bd39402c8b36879b587c33b83d22a1015afa1c9bc730ed582995816f1` |
| `openadapt_flow-4.2.0.tar.gz` | `3d58744f7dd1c9f64c04a74eed5d1e1ecbc0aa82f82c0e1502299db4befb57d7` |

Both digests match the files PyPI lists for `openadapt-flow` 4.2.0. The
`openadapt_flow/` tree in the sdist is byte-identical to `packages/flow/openadapt_flow/`
at the release tag.

## Environment

Create a clean Python 3.12 environment that includes `pip`, because each runner
records `pip freeze`. Download the Flow wheel and sdist from PyPI without
changing them and verify both digests. Install the downloaded wheel with the
`console` and `browser` extras, plus `requests`:

```bash
uv venv --seed -p 3.12 venv
VIRTUAL_ENV=venv uv pip install \
  "openadapt_flow-4.2.0-py3-none-any.whl[console,browser]" requests
venv/bin/python -m playwright install chromium
```

This resolved Python 3.12.13, `openadapt-types==0.24.3`, and
`playwright==1.65.3`, with Playwright-managed Chromium 159.0.8154.6
(revision `1255`). Because the wheel was installed from a local file, the
`openadapt-flow` line in each `dependency-freeze.txt` names that file without a
digest. Each `results.json` and `EVIDENCE_MANIFEST.json` binds the wheel
digest.

Check out the source at the release tag:

```bash
git clone https://github.com/OpenAdaptAI/OpenAdapt.git
git -C OpenAdapt checkout openadapt-flow-v4.2.0
# --flow-source is OpenAdapt/packages/flow
```

## What changed in the runners for Flow 4.x

Evals commit `bfd14d46ce29060dba0135aeb9066f7649db4793` adapts the runners to
three Flow changes. The measured workflow, conditions, arms, trial counts, and
oracles are unchanged.

- Flow releases are now tagged `openadapt-flow-v<version>` in the monorepo. The
  runners accept that form or the older `v<version>` and record the tag found.
- The wheel no longer ships `openadapt_flow.benchmark`. The DOM arms, the
  compiled-run helper, and the note generator are imported from
  `benchmark.harness` in the tagged source checkout. `openadapt_flow` itself
  still loads from the extracted wheel; each runner refuses to run if either
  import resolves elsewhere.
- `RestRecordVerifier` no longer has MockMed endpoint defaults. The transaction
  probe passes the read contract the fixture publishes
  (`mockmed_rest_read_kwargs()`: `/api/db`, key `records`, complete read).

## Encryption at rest

Flow 4.0 and later seal recordings, compiled bundles, and run directories at
rest by default. These runs kept that default, so the timings include it.
`setup.record_compile_trials[].workflow_file` is `workflow.json.enc`, and its
digest covers the ciphertext. Each `results.json` records the mode under
`environment.flow_at_rest`.

Two environment variables kept the run off the machine's own Flow keys:
`OPENADAPT_FLOW_AT_REST_HOME` pointed at an empty temporary directory, and
`OPENADAPT_FLOW_KEY_STORE=file` kept the generated keys in that directory
instead of the OS keychain. The keys were discarded after the run. Sealed
bundles and run directories live in temporary directories that the runners
delete; no retained evidence file is encrypted or needs those keys.

## Commands

Run these from Evals commit `bfd14d46ce29060dba0135aeb9066f7649db4793`, with
proxy variables unset so loopback traffic stays local:

```bash
export OPENADAPT_FLOW_AT_REST_HOME=/path/to/empty-key-home
export OPENADAPT_FLOW_KEY_STORE=file
export NO_PROXY=127.0.0.1,localhost
unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy

python scripts/run_current_flow_local_benchmark.py \
  --flow-source /path/to/OpenAdapt/packages/flow \
  --flow-wheel /path/to/openadapt_flow-4.2.0-py3-none-any.whl \
  --out out/current

python scripts/run_current_flow_local_benchmark.py \
  --flow-source /path/to/OpenAdapt/packages/flow \
  --flow-wheel /path/to/openadapt_flow-4.2.0-py3-none-any.whl \
  --out out/current/replication

python scripts/run_flow_transaction_probe.py \
  --flow-source /path/to/OpenAdapt/packages/flow \
  --flow-wheel /path/to/openadapt_flow-4.2.0-py3-none-any.whl \
  --out out/current/transaction_probe

python scripts/probe_remote_lease_safety.py \
  --flow-source /path/to/OpenAdapt/packages/flow \
  --flow-wheel /path/to/openadapt_flow-4.2.0-py3-none-any.whl \
  --out out/current/remote_lease_safety

python scripts/build_evidence_manifest.py out/current \
  --sdist-sha256 3d58744f7dd1c9f64c04a74eed5d1e1ecbc0aa82f82c0e1502299db4befb57d7
```

Each campaign retains its installed-package freeze, Python version,
`openadapt-types` version, browser version when applicable, and exact
Playwright Chromium revision. `EVIDENCE_MANIFEST.json` binds every verifier,
result, replication artifact, report, task/oracle contract, environment,
dependency snapshot, reliability-metric coverage, and maturity boundary.

The reports are the runners' output and were not edited. The comparison
report's section on a Flow-versus-zero-shot run is fixed text in the runner. It
says the live WAA replay path leaves WAA's checker unwired, which was true when
the runner was written. Since Evals #347, `openadapt-eval-flow --live` scores
replays with WAA's checker, tested with fakes only. No zero-shot comparison was
run for this set.

The manifest marks every campaign as `production_acceptance: false`. These are
local synthetic or contract-fixture results. They do not establish hosted,
customer-workflow, RDP-session, or Citrix-session production acceptance.
