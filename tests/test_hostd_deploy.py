"""deploy/hostd: the scripts and app files that run the engine as hostd apps.

hostd is not installed here, so a fake `hostctl` records what the scripts ask of it, and the app files they write are
parsed and checked against the keys hostd's app files accept (docs/apps.md in the hostd project)."""

import os
import stat
import subprocess
import threading
import time
import tomllib
import urllib.request

import pytest
import uvicorn

from opp.core.api import create_app
from opp.testing import REPO
from tests.test_feed_pipeline import pipeline  # noqa: F401  (three feeds over four items)

DEPLOY = REPO / "deploy" / "hostd"
RUNNERS = {"exec", "process", "flatpak", "url", "docker", "compose"}                 # hostd's runner types
APP_KEYS = {"status", "name", "icon", "runner", "surface", "extends", "env", "args", "restart", "autostart", "requires", "hidden",
            "under", "tile", "banner", "details", "folder", "instance", "window", "audio", "health", "match", "actions", "source"}
HEALTH_KEYS = {"http", "tcp", "start", "every"}


@pytest.fixture
def home(tmp_path):
    """A pretend hostd user: an empty home, and a hostctl that logs its calls and the secret it is given."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "hostctl.log"
    fake = bin_dir / "hostctl"
    fake.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\nif [ "$1 $2" = "secret set" ]; then cat > "{tmp_path}/secret-$3"; fi\n'
                    'if [ "$1" = ps ]; then echo "opportunity-web  running"; echo "opportunity-worker  running"; fi\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "home").mkdir()
    env = {**os.environ, "HOME": str(tmp_path / "home"), "PATH": f"{bin_dir}:{os.environ['PATH']}", "HOSTD_APPS": str(tmp_path / "apps"),
           "OPP_DATA": str(tmp_path / "data"), "OPP_MODELS": str(tmp_path / "models")}
    env.pop("OPP_CONTACT", None)
    return tmp_path, env, log


def install(home, *args):
    tmp, env, _ = home
    return subprocess.run(["bash", str(DEPLOY / "install.sh"), "--skip-python", *args], env=env, capture_output=True, text=True)


def app(tmp, name):
    return tomllib.loads((tmp / "apps" / f"{name}.toml").read_text())


class TestInstall:
    def test_it_writes_valid_app_files_for_every_app(self, home):
        tmp, _, _ = home
        r = install(home, "--contact", "me@example.org")
        assert r.returncode == 0, r.stderr
        for name in ("opportunity-web", "opportunity-worker", "opportunity-solver", "opportunity-screen"):
            data = app(tmp, name)
            assert set(data) <= APP_KEYS, f"{name}: keys hostd does not know: {set(data) - APP_KEYS}"
            assert data["runner"]["type"] in RUNNERS and set(data.get("health", {})) <= HEALTH_KEYS
            assert "@" not in (tmp / "apps" / f"{name}.toml").read_text().replace("<machine>", ""), f"{name}: an unfilled placeholder"

    def test_the_web_app_is_a_service_with_a_health_check_on_its_port(self, home):
        install(home, "--contact", "me@example.org", "--port", "9123")
        web = app(home[0], "opportunity-web")
        assert web["runner"]["type"] == "process" and "--port 9123" in web["runner"]["command"][2] and "--host 0.0.0.0" in web["runner"]["command"][2]
        assert web["health"]["http"] == "http://127.0.0.1:9123/healthz"
        assert web["restart"] == "always" and web["autostart"] is True
        assert web["env"]["OPP_AUTH"] == "none" and web["env"]["OPP_CONFIG"].endswith("/config/pipeline.yaml")

    def test_the_contact_address_is_a_secret_not_text_in_a_file(self, home):
        tmp, _, log = home
        install(home, "--contact", "me@example.org")
        assert (tmp / "secret-opp-contact").read_text() == "me@example.org"
        assert "secret set opp-contact" in log.read_text()
        for name in ("opportunity-web", "opportunity-worker"):
            assert app(tmp, name)["env"]["OPP_CONTACT"] == "{secret:opp-contact}"
            assert "me@example.org" not in (tmp / "apps" / f"{name}.toml").read_text()

    def test_the_worker_uses_the_host_gpu_directly_and_the_solver_over_localhost(self, home):
        install(home, "--contact", "me@example.org")
        worker = app(home[0], "opportunity-worker")
        assert worker["runner"]["type"] == "process" and worker["runner"]["command"][2].endswith("exec .venv/bin/opp run")
        assert worker["requires"] == ["opportunity-solver"] and worker["env"]["OPP_SOLVER"] == "http://127.0.0.1:8191/v1"
        assert worker["env"]["HF_HOME"].endswith("/models") and worker["env"]["OPP_DATA"].endswith("/data")
        solver = app(home[0], "opportunity-solver")
        assert solver["runner"] == {"type": "docker", "image": "ghcr.io/flaresolverr/flaresolverr:latest", "ports": ["127.0.0.1:8191:8191"]}

    def test_without_the_solver_nothing_refers_to_it(self, home):
        tmp, _, log = home
        install(home, "--contact", "me@example.org", "--no-solver")
        worker = app(tmp, "opportunity-worker")
        assert "requires" not in worker and "OPP_SOLVER" not in worker["env"] and not (tmp / "apps" / "opportunity-solver.toml").exists()
        assert "opportunity-solver" not in log.read_text()

    def test_the_screen_app_shows_the_page_and_can_be_left_out(self, home):
        tmp, _, _ = home
        install(home, "--contact", "me@example.org", "--port", "8123")
        assert app(tmp, "opportunity-screen") == {"name": "Opportunities", "runner": {"type": "url", "url": "http://127.0.0.1:8123/"}, "requires": ["opportunity-web"]}
        (tmp / "apps" / "opportunity-screen.toml").unlink()
        install(home, "--contact", "me@example.org", "--no-screen")
        assert not (tmp / "apps" / "opportunity-screen.toml").exists()

    def test_it_starts_the_apps_in_dependency_order_unless_told_not_to(self, home):
        tmp, _, log = home
        install(home, "--contact", "me@example.org")
        started = [line.split()[1] for line in log.read_text().splitlines() if line.split()[0] in ("restart", "start")]
        assert started == ["opportunity-solver", "opportunity-web", "opportunity-worker"]
        log.write_text("")
        install(home, "--no-start")
        assert not [line for line in log.read_text().splitlines() if line.startswith(("restart", "start"))]

    def test_running_it_again_changes_nothing_and_remembers_the_contact(self, home):
        tmp, _, _ = home
        install(home, "--contact", "me@example.org")
        before = {p.name: p.read_text() for p in (tmp / "apps").iterdir()}
        (tmp / "home" / ".config" / "hostd" / "secrets").mkdir(parents=True)
        (tmp / "home" / ".config" / "hostd" / "secrets" / "opp-contact").write_text("me@example.org")
        assert install(home).returncode == 0                                    # no --contact needed the second time
        assert {p.name: p.read_text() for p in (tmp / "apps").iterdir()} == before

    def test_the_first_run_needs_a_contact_address(self, home):
        r = install(home)
        assert r.returncode == 2 and "--contact" in r.stderr and not (home[0] / "apps").exists()

    @pytest.mark.parametrize("args, message", [(["--port", "eighty"], "must be a number"), (["--bogus"], "unknown option")])
    def test_bad_options_are_refused_before_anything_is_written(self, home, args, message):
        r = install(home, "--contact", "me@example.org", *args)
        assert r.returncode == 2 and message in r.stderr and not (home[0] / "apps").exists()

    def test_without_hostctl_it_says_so(self, home):
        tmp, env, _ = home
        env = {**env, "PATH": "/usr/bin:/bin"}
        r = subprocess.run(["bash", str(DEPLOY / "install.sh"), "--skip-python", "--contact", "x"], env=env, capture_output=True, text=True)
        assert r.returncode == 1 and "hostctl not found" in r.stderr

    def test_it_makes_the_data_and_model_folders(self, home):
        install(home, "--contact", "me@example.org")
        assert (home[0] / "data").is_dir() and (home[0] / "models").is_dir()


class TestUninstall:
    def test_it_removes_the_apps_and_keeps_the_data(self, home):
        tmp, env, log = home
        install(home, "--contact", "me@example.org")
        r = subprocess.run(["bash", str(DEPLOY / "uninstall.sh")], env=env, capture_output=True, text=True)
        assert r.returncode == 0 and not list((tmp / "apps").glob("*.toml"))
        assert (tmp / "data").is_dir() and "kept:" in r.stdout
        assert "stop opportunity-worker" in log.read_text()


class TestCheck:
    @pytest.fixture
    def live(self, pipeline):  # noqa: F811
        pipeline.process_feeds()
        pipeline.config.auth = "none"
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        srv = uvicorn.Server(uvicorn.Config(create_app(pipeline.config, pipeline.store), host="127.0.0.1", port=port, log_level="error"))
        t = threading.Thread(target=srv.run, daemon=True)
        t.start()
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        yield port
        srv.should_exit = True
        t.join(5)

    def run_check(self, home, port):
        tmp, env, _ = home
        return subprocess.run(["bash", str(DEPLOY / "check.sh")], env={**env, "PORT": str(port)}, capture_output=True, text=True)

    def test_a_healthy_service_passes(self, home, live):
        r = self.run_check(home, live)
        assert r.returncode == 0, r.stdout
        for expected in ("alive (/healthz)", "the page is served at /", "opportunity-web is running", "3 interests defined"):
            assert expected in r.stdout

    def test_a_service_that_is_down_fails_and_says_where(self, home):
        r = self.run_check(home, 9)
        assert r.returncode == 1 and "FAIL  http://127.0.0.1:9/healthz does not answer" in r.stdout and "something needs attention" in r.stdout

    def test_a_stopped_app_fails(self, home, live):
        tmp, env, _ = home
        (tmp / "bin" / "hostctl").write_text("#!/bin/sh\nexit 0\n")
        r = self.run_check(home, live)
        assert r.returncode == 1 and "opportunity-web is not running" in r.stdout


def test_every_script_parses():
    for script in ("install.sh", "update.sh", "check.sh", "uninstall.sh"):
        assert subprocess.run(["bash", "-n", str(DEPLOY / script)]).returncode == 0
        assert os.access(DEPLOY / script, os.X_OK), f"{script} is not executable"
