# Hosting on hostd

[hostd](https://github.com/davitizhgenti/hostd) turns a Linux mini PC into a home server. On it, the project's own
[`compose.yaml`](operations.md#docker-compose) runs as **one hostd app**: the page and API, the worker, and FlareSolverr,
started at boot, restarted when they fail. The project needs nothing from hostd beyond its compose runner, and hostd needs
nothing from the project beyond one app file: `deploy/hostd/` is a small, optional add-on that connects the two.

## Install

```bash
# once, as the admin: hostd's compose add-on (podman-compose)
sudo hostd-setup add compose

# as the hostd user
git clone <this repository> ~/scout && cd ~/scout
deploy/hostd/install.sh --contact you@example.org --gpu
```

`--contact` is sent in the User-Agent of every request so a website owner can reach you instead of blocking you; it is kept as
the hostd secret `scout-contact`, never in a file. The script:

1. builds the images (`localhost/scout:web`, `:worker`, and `:hostd` for the status page);
2. writes the compose project hostd runs, `~/.config/hostd/apps/scout/compose.yaml`: the project's `compose.yaml` with
   its build context made absolute, plus the GPU and the status service if chosen;
3. writes one app file, `~/.config/hostd/apps/scout.toml`, health-checked on `/healthz`;
4. starts the app.

Options: `--port N` (default 8480), `--gpu`, `--no-status`, `--no-build`, `--no-start`. Run it again to update after a
`git pull`; your configuration and databases are in volumes and are not touched. `deploy/hostd/uninstall.sh` removes the app
and keeps the volumes and images.

**Upgrading from before the rename.** The app used to be called `opportunity`. The installer retires that app, reuses its
contact secret, and copies its volumes (`hostd-opportunity_config`, `_data`, `_models`) to the new app's the first time, so
your configuration, databases and models come along; the old volumes are kept until you remove them with
`podman volume rm`. The worker renames the old `opp.db` to `scout.db` and splits its shared raw log into one database per
source on its first start. Variables named `OPP_*` keep working as `SCOUT_*`, and tokens already issued stay valid.

| Container | Does |
|---|---|
| `web` | the [page](page.md) and the [API](api.md) on port 8480; no login |
| `worker` | fetches each source on its timer, processes every 15 minutes, trains weekly, backs up nightly |
| `solver` | FlareSolverr, for the SIROP search only; not published |
| `status` | the page hostd's menu shows for the service (what is running, what runs next), on `127.0.0.1:8481`; it only reads the database |

**The GPU needs one root step that hostd does not do.** Rootless Podman reaches the card through NVIDIA's CDI spec:
`sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml` (from the `nvidia-container-toolkit` package), repeated after a
driver update. Without it the worker cannot use the card. The worker image carries the CUDA 12.6 build of PyTorch, the last
that supports a Pascal card such as the GTX 1050 Ti; any NVIDIA driver from the last few years is enough
(`sudo hostd-admin add nvidia` installs one).

## Day to day

| To | Do |
|---|---|
| See what runs | the service's page in hostd's menu, `hostctl ps`, and the *Status* tab of the web page |
| Read the logs | `podman logs hostd-opportunity_worker_1` (and `_web_1`, `_solver_1`) |
| Restart | `hostctl restart scout` |
| Change interests | the web page |
| Change sources, stages or schedules | edit `pipeline.yaml` in the `config` volume (`podman volume inspect hostd-opportunity_config` shows where), then `hostctl restart scout` |
| Update | `git pull && deploy/hostd/install.sh` |
| Remove | `deploy/hostd/uninstall.sh` (keeps the volumes and images) |

## Where things live

| What | Where |
|---|---|
| Configuration, feeds, profiles | the `config` volume (seeded from the project's defaults on the first start) |
| The core database, every source's database, backups | the `data` volume: `scout.db`, `sources/<name>.db`, `backups/<date>/` |
| Models | the `models` volume |
| The contact address | the hostd secret `scout-contact` |

**Back up.** The sources' databases and your labels are the irreplaceable parts. The worker writes a consistent copy of every
database nightly to `backups/` in the `data` volume and keeps 14; copy that folder off the machine now and then
([Operations](operations.md#backups-and-restore)).

## The network boundary

The page has **no login** and can change your interests. hostd's own stance applies: it is meant for a home network, not the
internet, and nothing here asks you to open a port to the internet. To use the page away from home, use hostd's **WireGuard**
or **Tailscale** add-on and browse to the machine's address over the tunnel. If you must share the network with people you do
not trust, set `edit_interests: false` in `pipeline.yaml` so they can look but not change, or put the page behind a reverse
proxy that asks for a password.

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| The app flips between starting and failed | The port is taken, or the config is invalid | `podman logs hostd-opportunity_web_1`; `--port` to change it |
| `/health` says `"device": "cpu"` with `--gpu` | No CDI spec, or no driver | `nvidia-smi` must work; make the CDI spec (above) |
| The page is empty for a long time | The first run is processing thousands of postings | *Status* shows the worker; its log shows batches; the feeds update about once a minute |
| SIROP search is flagged "returned nothing 3 times" | FlareSolverr is not running, or the site changed | `podman logs hostd-opportunity_solver_1`; or remove that source from `pipeline.yaml` |
| `hostctl: secret … not found` when the app starts | `scout-contact` was never set | `deploy/hostd/install.sh --contact you@example.org` |
