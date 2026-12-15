# Big 3 / Big 4 lead pipeline: Florida pilot

Code only. **No names, contact data, downloads or API keys are ever committed.**
Private data lives in the folder named by `BIG34_DATA_DIR`, outside this repo.

## Layout

| Path | What it does | Status |
|---|---|---|
| `config/pilot.toml` | Firms, titles, limits, spend cap, switches | Done |
| `pipeline/db.py` | Private SQLite: people, evidence, decisions, spend | Done |
| `pipeline/rules.py` | Step 1 pilot rules (firm, title, state, current, former) | Done |
| `pipeline/names.py` | Name matching: accents, hyphens, suffixes, joint owners | Done |
| `pipeline/sources/kpmg_bio.py` | Reads public KPMG US bio pages | Done |
| `pipeline/sources/pcaob.py` | Reads a hand-downloaded PCAOB Form AP file | Done, untested on real file |
| `pipeline/address/nal.py` | Florida NAL download and match levels | Done, fields to confirm vs. user guide |
| `pipeline/spend.py` | Spend guard: off by default, cap, no repeats, crash-safe | Done |
| `pipeline/contacts/tracerfy.py` | Tracerfy batch trace | Stub (step 4) |
| `pipeline/ghl/client.py` | GHL write plan, tag last, dedupe | Dry-run only (step 5) |
| `scripts/check_no_pii.py` | Pre-commit block on data files, emails, phones, keys, names | Done |

## Setup

```bash
export BIG34_DATA_DIR=/path/outside/repo
ln -sf ../../scripts/check_no_pii.py .git/hooks/pre-commit
python -m pipeline.cli init
python -m pytest -q
```

## Switches (all off)

- `spend.paid_calls_enabled` in config **and** `BIG34_ALLOW_SPEND=yes` for the run.
- `ghl.writes_enabled` in config.
- Keys: `TRACERFY_API_KEY`, `GHL_API_KEY`, `EMAIL_VERIFIER_API_KEY` from protected
  environment settings only.

## Sources and access notes

- **PCAOB**: pcaobus.org blocks scripts with a browser check. Download the Form AP
  file by hand into `BIG34_DATA_DIR`.
- **LinkedIn**: never scraped or automated.
- **Florida NAL**: free public download from floridarevenue.com, one county at a time.
