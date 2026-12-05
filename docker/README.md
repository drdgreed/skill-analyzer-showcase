# Running the analyzer inside a whole-process boundary

This is tier (b) of the harness specification's HRN-11: the analyzer, Claude Code, its hooks and any connector stand-ins run inside one container as a non-root user, with a read-only root filesystem, no Linux capabilities, `no-new-privileges`, a read-only mount for the skill sources, a read-write mount for run data only, and no route to the internet except a proxy that allows `api.anthropic.com` and nothing else. Dependencies are installed at build time (the setup phase); nothing is installed when the analyzer runs. Credentials are passed from your shell at run time and are never in the image.

The analyzer's own guard is still a deny-list of commands. This boundary is what makes a missed deny-list entry harmless: a command that gets past the guard still cannot read your home folder, reach the network, or write outside the run folder.

## Files

- `Dockerfile`: the image (setup phase). Pin the base image by digest before you rely on it.
- `docker-compose.yml`: the analyzer on an internal network with no route out, plus an `egress-proxy` container that is the only way out.
- `squid.conf`: the allowlist (`api.anthropic.com:443` only).
- `canary.sh`: runs inside the container and checks the boundary (non-root, no capabilities, no-new-privileges, read-only root and skills mount by mount flag, no host credentials or Docker socket, unrelated credential variables absent, direct egress refused, proxy allows only the API host). Exit 0 only if every probe that ran passed; `--strict` makes an unrun probe a failure.
- `run-isolated.sh`: starts the proxy, runs the canary in strict mode, and only then runs your command.
- `evidence/`: the output of the canary runs described below.

## Use

```
export SKILLS_DIR=~/skills     # mounted read-only
export WORK_ROOT=~/skill-analyzer-work                 # run data stays here, on your machine
export ANTHROPIC_API_KEY=...                           # or CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`); one of the two
docker compose -f docker/docker-compose.yml build      # from the repository root
docker/run-isolated.sh canary                          # must end with RESULT: all probes that ran passed (0 skipped)
docker/run-isolated.sh doctor --live                   # about $0.30; runs the safety canaries inside the boundary
docker/run-isolated.sh analyze /skills/<skill> --root /work/root --no-measure
```

On a Linux host the `WORK_ROOT` folder must be owned by uid 10001 (`sudo chown 10001:10001 "$WORK_ROOT"`); on Docker Desktop for Mac it is not needed. The canary fails with "/work is not writable" if you forget, which is how it was first found.

## What was tested, and what was not

Tested on 18 November 2026, in a cloud session where Docker Hub was blocked, so the real image could not be built there. The canary and the run flags were exercised against a stand-in image made from that session's own Python and coreutils (`docker import`), with `--network none`. Result: the hardened configuration passed every probe; loosening it made the canary fail each time (root user, writable root filesystem, capabilities present, skills mounted read-write, a credential variable in the environment, and `--strict` with no proxy configured). The run also found two defects in the first draft of the canary itself, a skills mount that looked read-only only because of file ownership, and a probe that depended on a command absent from minimal images; both are fixed. See `evidence/canary-standin-2026-11-18.txt`.

Not tested: building the real `Dockerfile` (needs Docker Hub and npm from your machine), the compose network and the `egress-proxy` allowlist (the proxy probes were skipped), Docker Desktop on macOS, and a live analyzer or `doctor --live` run inside the container. The first run on your laptop is that test. `canary.sh --strict` is the acceptance check: if it does not end with "all probes that ran passed (0 skipped)", the boundary is not proven and the analyzer should not be run in that configuration.
