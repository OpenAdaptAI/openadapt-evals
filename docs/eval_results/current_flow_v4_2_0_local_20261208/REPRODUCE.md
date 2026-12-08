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

Evals commit `bfd14d46ce29060dba0135aeb9066f7649db4793` adapted the runners to
three Flow changes. Evals commit `5538c1021a9229166850c68564ffe1a2203aef74`
then made the source and harness binding exact, and Evals commit
`f990cf74fd9482513d85447742ea69ef1c528ceb` closed three remaining gaps in it (the release identity, the
harness export, and the sealing rule below). This set was measured on that
last commit. The measured workflow, conditions, arms, trial counts, and
oracles are unchanged.

- Flow releases are now tagged `openadapt-flow-v<version>` in the monorepo. A
  bare `v<version>` names a different package there (`v2.2.0` is
  `openadapt-agent`). For a monorepo checkout the runners therefore require
  `--flow-source` to be exactly `packages/flow` and accept only the
  `openadapt-flow-v<version>` tag. They accept `v<version>` only at the root of
  a standalone `openadapt-flow` repository. In both cases the tag must resolve
  to the checked-out, tracked-clean commit, that commit must track
  `openadapt_flow/__init__.py` and a `pyproject.toml` whose `[project].name` is
  `openadapt-flow`, and `openadapt_flow/` must have no untracked or modified
  files. An unrelated repository that only carries the tag is refused. The
  version is read from the wheel metadata before anything is imported.
- The wheel no longer ships `openadapt_flow.benchmark`. The DOM arms, the
  compiled-run helper, and the note generator now come from
  `packages/flow/benchmark/harness` at the release tag. The runners never import
  it from the checkout. They export `packages/flow/benchmark` at the tagged
  commit with `git archive` into a fresh temporary directory, check that the
  archive holds exactly the regular files `git ls-tree` lists there, byte for
  byte, with no links, and import from that export with bytecode writing off.
  Nothing in the checkout, such as an ignored `.venv` or a stale `__pycache__`,
  can be imported in its place. They also refuse a `benchmark/` that has
  untracked or modified files. They then pin `benchmark` to the exported
  directory so that no other `benchmark` package can take its place. Each `results.json` records the
  harness origin and its git tree (`2766ae4e5a2cd0fd11a8cc2f9f683884e0c3fb8a`)
  under `source.flow.harness`. Flow 1.x wheels that do ship
  `openadapt_flow.benchmark` still load it from the extracted wheel.
  `openadapt_flow` itself always loads from the extracted wheel, and each
  runner refuses to run if any of these imports resolves elsewhere.
- `RestRecordVerifier` no longer has MockMed endpoint defaults. The transaction
  probe passes the read contract the fixture publishes
  (`mockmed_rest_read_kwargs()`: `/api/db`, key `records`, complete read).

## Encryption at rest

Flow 4.0 and later seal recordings, compiled bundles, and run directories at
rest by default. These runs kept that default, so the timings include it.
`setup.record_compile_trials[].workflow_file` is `workflow.json.enc`, and its
digest covers the ciphertext. Each `results.json` records the mode under
`environment.flow_at_rest` as `sealed (default mode, key store file)`. The runner
works this out by following Flow's `at_rest.seal_new` step by step: strict mode
seals even when encryption is turned off; otherwise an active
`plaintext_draft` block writes plaintext; otherwise `OPENADAPT_ENCRYPT_AT_REST`
is validated (a mistyped value raises, even when
`OPENADAPT_FLOW_PLAINTEXT_AT_REST` is set) and either opt-out writes
plaintext; otherwise the release default applies. It does not call Flow
functions that write the plaintext ledger.

Two environment variables kept the run off the machine's own Flow keys:
`OPENADAPT_FLOW_AT_REST_HOME` pointed at an empty temporary directory, and
`OPENADAPT_FLOW_KEY_STORE=file` kept the generated keys in that directory
instead of the OS keychain. The keys were discarded after the run. Sealed
bundles and run directories live in temporary directories that the runners
delete; no retained evidence file is encrypted or needs those keys.

## Commands

Run these from Evals commit `f990cf74fd9482513d85447742ea69ef1c528ceb`, with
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
