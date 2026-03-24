# ayon-backend — Spuree Edition

This is a fork of [ynput/ayon-backend](https://github.com/ynput/ayon-backend) with Spuree-specific additions.

---

## Spuree-Specific Additions

### StorageCheckWorker (`ayon_server/background/storage_check.py`)

Background worker that runs at startup and every 10 minutes. Detects addon files missing from
the `/addons` volume (e.g. after EFS remount or ECS task restart) and automatically queues
reinstalls from the Ynput market.

Registered in `ayon_server/background/workers.py`.

### `fix_server.py`

Manual one-shot recovery script. Run after a storage wipe when you need to recover fully and
can't wait for the background worker (or when the dep package also needs rebuilding).

---

## Runbook: Storage Inconsistency After EFS Wipe

**Symptoms:** Server starts but addons are missing/broken; dependency package is stale; launcher
cannot download addons.

**Root cause:** The EFS `/addons` volume was wiped (ECS container restart, EFS unmount/remount,
volume replacement). The database still references addon versions that no longer exist on disk.

### Automatic recovery (no action needed)

`StorageCheckWorker` detects missing addons at startup and queues market reinstalls automatically.
Watch logs for:

```
storage_check: N addon(s) missing from disk — queuing reinstall from market
storage_check: queued reinstall of <addon> <version>
```

After all installs finish, restart the server to reload the addons.

### Manual recovery (full reset)

Use `fix_server.py` when you also need to rebuild the dependency package, or want to force
everything in one shot:

```bash
# Full recovery: register installer + reinstall missing addons + rebuild dep package
python fix_server.py \
  --server https://ayon-dev.spuree.com \
  --api-key YOUR_ADMIN_API_KEY \
  --full-recovery
```

Individual flags:
- `--rebuild-dep-package` — also rebuild and re-upload the dependency package
- `--force-reinstall-all` — reinstall all bundle addons, not just missing ones
- `--wait` — block until each install event completes (slower but confirms success)

**Prerequisite:** `ayon-dependencies-tool` must be set up before `--rebuild-dep-package` works:

```bash
cd ../ayon-dependencies-tool
./start.sh install   # one-time setup — installs Poetry + project deps into .poetry/
```

The script calls `.poetry/bin/poetry` directly. Do NOT prepend a custom Python to PATH before
running it — doing so causes Poetry to resolve a different virtualenv and fail with
`ModuleNotFoundError: No module named 'poetry'`.

---

## AWS Infrastructure Notes (Spuree dev: `ayon-dev.spuree.com`)

### EFS SSM Parameters (required for CDK diff/deploy)

CDK looks up these SSM parameters at synth time. If they are missing, `cdk diff` fails with
`SSM parameter not available`. Create them once after provisioning EFS:

| Parameter | Value source |
|-----------|-------------|
| `/infra/efs/ayon-storage/filesystem-id` | EFS console → File system ID (`fs-...`) |
| `/infra/efs/ayon-storage/security-group-id` | VPC console → Security group attached to the EFS mount target (`sg-...`) |

```bash
# Example — replace values with actual IDs
aws ssm put-parameter --profile cheehoo-sso \
  --name /infra/efs/ayon-storage/filesystem-id \
  --value fs-XXXXXXXXXXXXXXXXX --type String

aws ssm put-parameter --profile cheehoo-sso \
  --name /infra/efs/ayon-storage/security-group-id \
  --value sg-XXXXXXXXXXXXXXXXX --type String
```

### AWS credentials

Use the `cheehoo-sso` profile. If credentials are expired:

```bash
aws sso login --profile cheehoo-sso
```

---

## Merging upstream changes

```bash
git fetch origin          # origin = ynput/ayon-backend
git merge origin/develop  # or rebase — keep spuree-edition on top
```
