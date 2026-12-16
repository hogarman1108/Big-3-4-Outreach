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

## Commands, in build order

```bash
python -m pipeline.cli candidates      # step 3: Florida candidate list
python -m pipeline.cli dry-run         # step 4: what would go to Tracerfy and GHL
python -m pipeline.cli add --limit 5   # steps 5-6: write to GHL (blocked unless switched on)
python -m pipeline.cli report          # step 7 / progress sheet: counts only
python -m pipeline.cli report --outcomes FILLED.csv   # import call/email outcomes
```

## Switches (all off)

- `spend.paid_calls_enabled` in config **and** `BIG34_ALLOW_SPEND=yes` for the run.
- `ghl.writes_enabled` in config **and** `BIG34_ALLOW_GHL=yes` for the run.
- Keys are network secrets in the cloud environment settings; the proxy adds them to
  requests (code sends the placeholder `proxy-injected`). Never in code, chat or git.

## Pilot decisions (Javier, 2026-12-15)

- **Email only.** `contact.use_phones = false`: no phone data goes to GHL; SMS and
  calls are both set to DND. Tier A (email + phone) is not used; Tier B = verified email.
- **Verifier dropped for now.** `verify.provider = "none"`: no email counts as
  verified, so nobody can be added until a verifier is chosen. The memo requires one.

- **Unverified emails allowed** (2026-12-16): top-ranked Tracerfy email, Source says
  "(email unverified)".
- **Two emails** (2026-12-16): a work email published on the firm bio is primary, the
  top Tracerfy email is additional; Javier confirmed the workflow emails both.
- **Tags** `Big3Lead` / `Big4Lead`; account automations' `new lead` and `dnd` tags are
  removed after tagging (DND settings stay on).

## GHL write rules

Duplicate check (email, then name + firm) -> create -> fill fields -> DND -> read
back and compare -> add tag last (separate add-tags call; tags in a create/update
body replace existing tags). Duplicates, read-back mismatches and a crash during
create go to review. Each step is logged, so a rerun resumes without duplicates.
Max 7 per firm, 25 in total. Fields sent: name, email, city, state, time zone, firm
(Company Name), data source (Source), title (Big34Title), match strength. The location
ID lives in `BIG34_DATA_DIR/ghl_local.json`; custom field IDs are looked up read-only.

## Sources and access notes

- **PCAOB**: pcaobus.org blocks scripts with a browser check. Download the Form AP
  file by hand into `BIG34_DATA_DIR`.
- **LinkedIn**: never scraped or automated.
- **Florida NAL**: free public download from floridarevenue.com, one county at a time.
