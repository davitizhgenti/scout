# Hosting on hostd

[hostd](https://github.com/davitizhgenti/hostd) turns a Linux mini PC into a home server. This page runs the Opportunity Engine
on it as a service: the web page and API, the worker that fetches and processes, and (if you want it) FlareSolverr, started at
boot, restarted when they fail, with the NVIDIA card doing the machine-learning work. For other hosts see
[Operations](operations.md#docker-compose).

## What you get

| hostd app | Runs | Notes |
|---|---|---|
| `opportunity-web` | `opp serve` on port 8480 | the [page](page.md) and the [API](api.md); health-checked on `/healthz`; no login |
| `opportunity-worker` | `opp run` | fetches each source on its timer, processes every 15 minutes, trains weekly, backs up nightly. **Exactly one** |
| `opportunity-solver` | FlareSolverr in a container | optional; only the SIROP search needs it. Reachable from the machine only |
| `opportunity-screen` | the page in hostd's kiosk browser | optional; shows the page on the connected screen |

The web app and the worker are plain **processes** that use the host's NVIDIA driver directly: no container and no GPU
passthrough. hostd's container runner passes through only an image and ports (no volumes or devices), and rootless Podman would
need a root-only device setup that hostd deliberately does not do, so running natively is the simple and robust route.

Both read the same SQLite database, which lives in `~/.local/share/opportunity`. They share one checkout of the project, its virtual
environment and its `config/` folder.

## Before you start

- hostd installed and running, as the user it runs as (called `screen` in its docs). The commands below run as that user.
- **For the GPU**: an NVIDIA driver that works. `sudo hostd-admin prepare` installs one when it finds an NVIDIA card, and
  `sudo hostd-admin add nvidia` replaces Debian's with NVIDIA's 580 branch, the last that supports a Pascal card such as the GTX
  1050 Ti. `nvidia-smi` must print the card. Any driver from the last few years is enough for the CUDA 12.6 build of PyTorch.
- Python 3.11 or newer, `git`, and about 5 GB of disk for PyTorch and the models.
- Optional: the **WireGuard** or **Tailscale** add-on, to reach the page from your phone and laptop ([below](#the-network-boundary)).

## Install

```bash
git clone <this repository> ~/opportunity && cd ~/opportunity
deploy/hostd/install.sh --contact you@example.org
```

`--contact` is sent in the User-Agent of every request so a website owner can reach you instead of blocking you. It is stored as
the hostd secret `opp-contact` and never written to a file. The script:

1. builds `~/opportunity/.venv` with PyTorch for CUDA 12.6 (the last build with Pascal support, `torch<2.15`) and the project's
   machine-learning extra, pinned by `constraints.txt`;
2. writes the app files into `~/.config/hostd/apps/` with your paths and port filled in;
3. starts `opportunity-solver`, `opportunity-web` and `opportunity-worker`, in that order.

Options: `--port N` (default 8480), `--no-solver`, `--cpu` (CPU-only PyTorch), `--no-ml` (rules only, a much smaller install),
`--no-screen`, `--no-start`. It is safe to run again; it rewrites the app files and restarts the apps.

Then **check it**:

```bash
deploy/hostd/check.sh
```

```
the machine
  ok    GPU: NVIDIA GeForce GTX 1050 Ti, 580.xx
  ok    PyTorch sees the GPU (CUDA 12.6)
hostd
  ok    opportunity-web is running
  ok    opportunity-worker is running
the service on port 8480
  ok    alive (/healthz)
  ok    the page is served at /
  WARN  processing is stale (no finished run in 6 hours; it may still be on its first run); 0 opportunities; device cuda
  WARN  0 interests defined (create one in the page, Interests tab)
```

`device cuda` is the proof the GPU is in use. The first run is slow because the models download (a couple of GB) and every source
is fetched and processed from scratch; the worker saves in batches, so the page fills as it goes.

Open `http://<machine>:8480/`, go to **Interests**, and [define what you want](interests.md). The shipped `config/feeds/` files
(`quant-internships`, `study-abroad`) are examples: they are for the person in `config/profiles/davit.yaml`, so edit or replace
them first.

## Or: as container images

The alternative to the native install: the same service as **images**, started by hostd's `compose` runner. Nothing is installed on
the host except the images and two files in hostd's apps folder, and removing it leaves the machine as it was.

```bash
# once, as the admin: hostd's compose add-on (podman-compose)
sudo hostd-setup add compose           # if it says the add-on needs root: sudo hostd-admin add compose

# as the hostd user
git clone <this repository> ~/opportunity && cd ~/opportunity
deploy/hostd/install-container.sh --contact you@example.org --gpu
```

It builds two images and writes one hostd app, `opportunity`, whose compose project runs three containers:

| Container | Image | Does |
|---|---|---|
| `web` | `localhost/opportunity:web` (about 250 MB, no PyTorch) | the page and API on port 8480; runs as the unprivileged user `opp`; health-checked on `/healthz` |
| `worker` | `localhost/opportunity:worker` (about 7.6 GB with CUDA 12.6 PyTorch, or much less with `--cpu` / `--no-ml`) | `opp run` |
| `solver` | FlareSolverr | only the SIROP search needs it; not published to the network |

State is in three named volumes: `config` (seeded from the defaults the first time the container starts, then yours to edit:
`podman volume inspect` shows where it is, or use `podman exec`), `data` (the database and backups) and `models`.

**The GPU in a container needs one root step that hostd does not do.** Rootless Podman reaches the card through a CDI spec made by
NVIDIA's container toolkit: `sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml` (from the `nvidia-container-toolkit`
package), repeated after a driver update. `--gpu` adds the device to the worker; without the spec the worker still starts and falls
back to the CPU (`/health` then reports `"device": "cpu"`). If you would rather not do that, use the native install above,
which needs nothing of the kind. The image itself carries the CUDA 12.6 build of PyTorch and supports compute capability 6.1 (it
is built for 6.0 and up, and 6.1 runs 6.0 code).

| | Native (`install.sh`) | Containers (`install-container.sh`) |
|---|---|---|
| The GPU | host driver directly; nothing else needed | needs the CDI spec above |
| Installed on the host | a virtual environment in the checkout | only images and volumes |
| Update | `update.sh` (git pull, pip, restart) | `git pull`, then `install-container.sh --no-start`, then `hostctl restart opportunity` |
| Logs | the user journal | `podman logs <container>` |
| Edit `config/` | files in the checkout | inside the `config` volume (`podman exec`, or mount a folder instead) |

You can also run the three containers without hostd, with any compose tool:

```bash
deploy/container/build.sh                 # or --cpu, or --no-ml
OPP_CONTACT=you@example.org podman compose -f deploy/container/compose.yaml up -d
```

The images are built here and used here; they contain the project's default configuration, including its example profile, so do not
publish them to a public registry as they are.

## Day to day

| To | Do |
|---|---|
| See what runs | `hostctl ps`, and the *Status* tab of the page |
| Read the logs | each app runs in its own systemd user unit, so its output is in the user journal: `journalctl --user -n 200 \| grep -i opportunity` |
| Restart | `hostctl restart opportunity-worker` |
| Change interests | the page, or edit `config/feeds/*.yaml` (the worker notices within 30 seconds) |
| Change sources, stages or schedules | edit `config/pipeline.yaml`, run `opp check`, then `hostctl restart opportunity-worker opportunity-web` |
| Update | `deploy/hostd/update.sh` (pulls, reinstalls, runs `opp check`, restarts both apps; your data is untouched) |
| Remove | `deploy/hostd/uninstall.sh` (removes the apps; keeps the data and models) |

hostd's own `hostctl config follow` can keep the app files in a git repository; the files `install.sh` writes are ordinary app
files, so you can copy them there and delete the installer's copy.

## Where things live

| What | Where |
|---|---|
| Database, backups | `~/.local/share/opportunity/` (`opp.db`, `backups/`) |
| Models | `~/.cache/opportunity-models/` |
| Config, feeds, profiles | `~/opportunity/config/` |
| Your interests made in the page | the database (feeds made here), the config folder (feeds from files) |
| The contact address | the hostd secret `opp-contact` |
| IMAP password (only if you enable the mailbox source) | `hostctl secret set opp-imap-password`, and put `{secret:opp-imap-password}` in the worker's `env` as `IMAP_PASSWORD` |

**Back up the database.** The raw log and your labels are the irreplaceable parts. The worker writes a consistent copy nightly to
`backups/` and keeps 14; copy that folder off the machine (to another disk or a cloud drive) because a copy on the same disk is
not a backup. Restoring is stopping the apps and putting a backup in place as `opp.db` ([Operations](operations.md#backups-and-restore)).

## The network boundary

The page has **no login** and can change your interests. hostd's own stance applies: it is meant for a home network, not the
internet, and nothing here asks you to open a port to the internet. To use the page away from home, use hostd's **WireGuard**
add-on (one forwarded UDP port that answers only keys you added) or its **Tailscale** add-on, and browse to the machine's address
over the tunnel. If you must share the machine's network with people you do not trust, set `edit_interests: false` in
`config/pipeline.yaml` so they can look but not change, or put the page behind a reverse proxy that asks for a password.

The apps listen on `0.0.0.0` so other devices on the network can reach them; hostd's firewall is the place to narrow that. The
FlareSolverr container is published on `127.0.0.1` only.

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `check.sh`: *PyTorch is installed but cannot use the GPU* | The driver is missing, or PyTorch is a CPU build | `nvidia-smi` must work; reinstall with `deploy/hostd/install.sh` (not `--cpu`) |
| *no NVIDIA driver answered* | The add-on is not installed or the machine was not rebooted after it | `sudo hostd-admin prepare` (or `sudo hostd-admin add nvidia`), reboot |
| `opportunity-web` flips between starting and failed | The port is taken, or `opp check` fails | the user journal (see above); `--port` to change it; `opp check` by hand |
| The page says *This server asks for tokens* | `auth` is `tokens` | The app files set `OPP_AUTH=none`; check they are the ones installed (`hostctl get apps opportunity-web`) |
| The page is empty for a long time | The first run is processing thousands of postings | *Status* shows the worker; its journal shows batches ("processed 200 raw records"); the feeds update about once a minute |
| *processing is stale* in `check.sh` for hours | The worker is not running, or crashed | `hostctl ps`; the worker's journal |
| SIROP search is flagged "returned nothing 3 times" | FlareSolverr is not running, or the site changed | `hostctl ps` for `opportunity-solver`; or remove that source from `config/pipeline.yaml` |
| An edit made in the page does not show | The worker is busy with a long run | The watcher waits for the current processing run to finish; *Status* shows when it last ran |
| `hostctl: secret … not found` when an app starts | `opp-contact` was never set | `deploy/hostd/install.sh --contact you@example.org` |

## What the installer deliberately does not do

It does not need root, and it does not touch hostd, its configuration or its other apps. It does not open any port to the internet.
It does not install the NVIDIA driver (that is hostd's add-on). It does not start the optional mailbox source: add the secrets
and enable it in `config/pipeline.yaml` yourself.
