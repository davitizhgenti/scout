"""How it runs: the image (Dockerfile and entrypoint), the compose project, and the hostd add-on that runs that project as
one hostd app. A fake `podman` and `hostctl` record what the installer asks of them. Set OPP_IMAGE_TESTS=1 to also build
and run the real image (needs podman or docker and network access)."""

import os
import re
import shutil
import stat
import subprocess
import time
import tomllib
import urllib.request

import pytest
import yaml

from opp.testing import REPO

HOSTD = REPO / "deploy" / "hostd"
ENTRYPOINT = REPO / "deploy" / "entrypoint.sh"
DOCKERFILE = (REPO / "Dockerfile").read_text()
COMPOSE_TEXT = (REPO / "compose.yaml").read_text()
COMPOSE = yaml.safe_load(COMPOSE_TEXT)
GPU = yaml.safe_load((REPO / "compose.gpu.yaml").read_text())


class TestDockerfile:
    def stage(self, name):
        parts = re.split(r"^FROM ", DOCKERFILE, flags=re.M)[1:]
        return next(p for p in parts if re.search(rf"\bAS {re.escape(name)}\s*$", p.splitlines()[0]))

    def test_it_has_the_stages_the_scripts_build(self):
        assert re.findall(r"^FROM .* AS ([\w-]+)", DOCKERFILE, flags=re.M) == ["base", "core", "ml-build", "ml"]
        for text in (COMPOSE_TEXT, (HOSTD / "install.sh").read_text()):
            assert "target: core" in text or "--target core" in text
            assert "target: ml" in text or "--target ml" in text

    def test_the_program_never_runs_as_root(self):
        assert "useradd --system --uid 10001" in DOCKERFILE
        for target in ("core", "ml"):
            assert "USER opp" in self.stage(target), f"{target} would run as root"
        assert "USER" not in self.stage("base").replace("USER opp", "")        # root only while installing

    def test_state_is_in_three_folders_owned_by_that_user(self):
        assert "mkdir -p /config /data /models && chown opp:opp /config /data /models" in DOCKERFILE
        assert "OPP_CONFIG=/config/pipeline.yaml" in DOCKERFILE and "OPP_DATA=/data" in DOCKERFILE and "HF_HOME=/models" in DOCKERFILE

    def test_the_defaults_and_entrypoint_are_baked_in(self):
        assert "COPY config /opt/opportunity/config-default" in DOCKERFILE
        assert 'ENTRYPOINT ["opportunity-entrypoint"]' in DOCKERFILE and ENTRYPOINT.exists()

    def test_the_web_image_serves_on_one_port_with_a_health_check(self):
        core = self.stage("core")
        assert "EXPOSE 8480" in core and "/healthz" in core and "HEALTHCHECK" in core
        assert 'CMD ["opp", "serve", "--host", "0.0.0.0", "--port", "8480"]' in core
        assert 'CMD ["opp", "run"]' in self.stage("ml")

    def test_torch_is_pinned_below_the_release_that_drops_pascal(self):
        ml = self.stage("ml-build")
        assert '"torch<2.15"' in ml and "-c constraints.txt" in ml and "ARG TORCH_INDEX" in ml

    def test_nothing_personal_or_secret_enters_the_build_context(self):
        ignored = (REPO / ".dockerignore").read_text().split()
        for path in (".env", "data", ".git", ".venv", "tests"):
            assert path in ignored
        assert "deploy" not in ignored and "deploy/entrypoint.sh" not in ignored     # the entrypoint must be in the context


class TestEntrypoint:
    def run(self, tmp_path, *command, config_ro=False, existing=None):
        config = tmp_path / "config"
        config.mkdir()
        defaults = tmp_path / "defaults"
        (defaults / "feeds").mkdir(parents=True)
        (defaults / "pipeline.yaml").write_text("default: true\n")
        (defaults / "feeds" / "a.yaml").write_text("title: A\n")
        for name, text in (existing or {}).items():
            (config / name).write_text(text)
        if config_ro:
            config.chmod(0o555)
        env = {**os.environ, "OPP_CONFIG": str(config / "pipeline.yaml"), "OPP_DEFAULT_CONFIG": str(defaults)}
        try:
            return subprocess.run(["sh", str(ENTRYPOINT), *command], env=env, capture_output=True, text=True), config
        finally:
            config.chmod(0o755)

    def test_an_empty_config_folder_is_seeded_and_the_command_runs(self, tmp_path):
        r, config = self.run(tmp_path, "echo", "started")
        assert r.returncode == 0 and r.stdout.strip() == "started" and "seeding" in r.stderr
        assert (config / "pipeline.yaml").read_text() == "default: true\n" and (config / "feeds" / "a.yaml").exists()

    def test_an_existing_configuration_is_never_touched(self, tmp_path):
        r, config = self.run(tmp_path, "true", existing={"pipeline.yaml": "mine: true\n"})
        assert (config / "pipeline.yaml").read_text() == "mine: true\n" and not (config / "feeds").exists() and "seeding" not in r.stderr

    def test_a_read_only_config_is_left_alone(self, tmp_path):
        if os.geteuid() == 0:
            pytest.skip("root can write to a read-only folder")
        r, config = self.run(tmp_path, "echo", "ok", config_ro=True)
        assert r.returncode == 0 and r.stdout.strip() == "ok" and not (config / "pipeline.yaml").exists()

    def test_the_commands_exit_status_and_arguments_pass_through(self, tmp_path):
        r, _ = self.run(tmp_path, "sh", "-c", "echo \"$0 $1\"; exit 7", "a b", "c")
        assert r.returncode == 7 and r.stdout.strip() == "a b c"


class TestCompose:
    def test_three_services_share_the_state_in_named_volumes(self):
        services = COMPOSE["services"]
        assert set(services) == {"web", "worker", "solver"} and set(COMPOSE["volumes"]) == {"config", "data", "models"}
        assert {"config:/config", "data:/data"} <= set(services["web"]["volumes"]) <= set(services["worker"]["volumes"])
        assert services["web"]["image"] == "localhost/opportunity:web" and services["worker"]["image"] == "localhost/opportunity:worker"

    def test_it_builds_its_own_images_without_a_script(self):
        assert COMPOSE["services"]["web"]["build"] == {"context": ".", "target": "core"}
        assert COMPOSE["services"]["worker"]["build"]["target"] == "ml"

    def test_the_page_is_open_and_a_contact_address_is_required(self):
        for name in ("web", "worker"):
            env = COMPOSE["services"][name]["environment"]
            assert env["OPP_AUTH"] == "${OPP_AUTH:-none}" and env["OPP_CONTACT"].startswith("${OPP_CONTACT:?")

    def test_the_worker_reaches_flaresolverr_by_name_and_only_the_page_is_published(self):
        assert COMPOSE["services"]["worker"]["environment"]["OPP_SOLVER"] == "http://solver:8191/v1"
        assert "ports" not in COMPOSE["services"]["solver"] and "ports" not in COMPOSE["services"]["worker"]
        assert COMPOSE["services"]["web"]["ports"] == ["${OPP_PORT:-8480}:8480"]
        assert "/healthz" in " ".join(COMPOSE["services"]["web"]["healthcheck"]["test"])

    def test_the_gpu_overlay_gives_the_worker_the_card_and_a_cuda_build(self):
        worker = GPU["services"]["worker"]
        assert worker["devices"] == ["nvidia.com/gpu=all"] and worker["build"]["args"]["TORCH_INDEX"].endswith("/cu126")


@pytest.fixture
def machine(tmp_path):
    """A fake hostd user with fake hostctl and podman that log what they are asked."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    for tool in ("hostctl", "podman"):
        script = bin_dir / tool
        script.write_text(f'#!/bin/sh\necho "{tool} $@" >> "{log}"\n'
                          + ('if [ "$1 $2" = "secret set" ]; then cat > "' + str(tmp_path) + '/secret-$3"; fi\n' if tool == "hostctl" else ""))
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "home").mkdir()
    env = {**os.environ, "HOME": str(tmp_path / "home"), "PATH": f"{bin_dir}:{os.environ['PATH']}", "HOSTD_APPS": str(tmp_path / "apps")}
    env.pop("OPP_CONTACT", None)
    return tmp_path, env, log


def run(machine, script, *args):
    return subprocess.run(["bash", str(script), *args], env=machine[1], capture_output=True, text=True)


class TestTheHostdAddon:
    def install(self, machine, *args):
        r = run(machine, HOSTD / "install.sh", *args)
        apps = machine[0] / "apps"
        return r, apps

    def calls(self, machine, tool):
        return [line.removeprefix(tool + " ") for line in machine[2].read_text().splitlines() if line.startswith(tool)]

    def test_it_writes_one_compose_app_running_the_projects_compose_file(self, machine):
        r, apps = self.install(machine, "--contact", "me@example.org", "--port", "9100", "--no-build")
        assert r.returncode == 0, r.stderr
        app = tomllib.loads((apps / "opportunity.toml").read_text())
        assert app["runner"] == {"type": "compose", "file": "opportunity/compose.yaml"}
        assert app["health"]["http"] == "http://127.0.0.1:9100/healthz" and app["env"]["OPP_PORT"] == "9100"
        assert app["env"]["OPP_CONTACT"] == "{secret:opp-contact}" and app["autostart"] is True
        assert "@" not in (apps / "opportunity.toml").read_text()
        compose = yaml.safe_load((apps / "opportunity" / "compose.yaml").read_text())
        assert compose["services"]["web"]["build"]["context"] == str(REPO)                   # runs from hostd's apps folder
        assert set(compose["services"]) == {"web", "worker", "solver", "status"}

    def test_the_contact_is_a_secret_and_the_app_is_started(self, machine):
        r, _ = self.install(machine, "--contact", "me@example.org", "--no-build")
        assert r.returncode == 0 and (machine[0] / "secret-opp-contact").read_text() == "me@example.org"
        assert any(c.startswith(("restart opportunity", "start opportunity")) for c in self.calls(machine, "hostctl"))

    def test_hostds_menu_gets_a_status_page_unless_told_not_to(self, machine):
        _, apps = self.install(machine, "--contact", "me@example.org", "--no-build", "--no-start")
        assert tomllib.loads((apps / "opportunity.toml").read_text())["status"] == {"url": "http://127.0.0.1:8481/status"}
        _, apps = self.install(machine, "--contact", "me@example.org", "--no-build", "--no-start", "--no-status")
        assert "status" not in tomllib.loads((apps / "opportunity.toml").read_text())
        assert "status" not in yaml.safe_load((apps / "opportunity" / "compose.yaml").read_text())["services"]

    def test_with_gpu_the_worker_asks_for_the_card_and_without_it_does_not(self, machine):
        _, apps = self.install(machine, "--contact", "me@example.org", "--no-build", "--no-start", "--gpu")
        worker = yaml.safe_load((apps / "opportunity" / "compose.yaml").read_text())["services"]["worker"]
        assert worker["devices"] == ["nvidia.com/gpu=all"]
        _, apps = self.install(machine, "--contact", "me@example.org", "--no-build", "--no-start")
        assert "devices" not in yaml.safe_load((apps / "opportunity" / "compose.yaml").read_text())["services"]["worker"]

    def test_it_builds_the_images_with_a_cuda_build_only_for_the_gpu(self, machine):
        self.install(machine, "--contact", "me@example.org", "--no-start", "--gpu")
        builds = self.calls(machine, "podman")
        assert len(builds) == 3 and all("--format docker" in b for b in builds)          # docker format keeps the health check
        assert "-t localhost/opportunity:web" in builds[0] and "/cu126" in builds[1] and "opportunity:hostd" in builds[2]
        machine[2].write_text("")
        self.install(machine, "--contact", "me@example.org", "--no-start", "--no-status")
        assert [("/cpu" in b) for b in self.calls(machine, "podman")] == [False, True]

    @pytest.mark.parametrize("args, message", [(["--port", "x"], "must be a number"), (["--bogus"], "unknown option")])
    def test_bad_options_write_nothing(self, machine, args, message):
        r, apps = self.install(machine, "--contact", "me@example.org", *args)
        assert r.returncode == 2 and message in r.stderr and not apps.exists()

    def test_the_first_run_needs_a_contact(self, machine):
        r, apps = self.install(machine, "--no-build")
        assert r.returncode == 2 and "contact" in r.stderr and not apps.exists()

    def test_uninstall_removes_the_app_and_keeps_the_data(self, machine):
        _, apps = self.install(machine, "--contact", "me@example.org", "--no-build", "--no-start")
        r = run(machine, HOSTD / "uninstall.sh")
        assert r.returncode == 0 and not (apps / "opportunity.toml").exists() and not (apps / "opportunity").exists()
        assert "stop opportunity" in self.calls(machine, "hostctl") and not self.calls(machine, "podman")


def test_the_scripts_parse_and_are_executable():
    for path in (ENTRYPOINT, HOSTD / "install.sh", HOSTD / "uninstall.sh"):
        assert os.access(path, os.X_OK), f"{path.name} is not executable"
    for path in (HOSTD / "install.sh", HOSTD / "uninstall.sh"):
        assert subprocess.run(["bash", "-n", str(path)]).returncode == 0
    assert subprocess.run(["sh", "-n", str(ENTRYPOINT)]).returncode == 0


ENGINE = shutil.which("podman") or shutil.which("docker")


@pytest.mark.skipif(not (os.environ.get("OPP_IMAGE_TESTS") and ENGINE), reason="set OPP_IMAGE_TESTS=1 (and have podman or docker) to build and run the image")
def test_the_real_image_starts_seeds_its_config_and_answers(tmp_path):
    tag = "localhost/opportunity-test:web"
    build = [ENGINE, "build"] + (["--format", "docker"] if "podman" in ENGINE else []) + ["--target", "core", "-t", tag, str(REPO)]
    assert subprocess.run(build, capture_output=True, text=True).returncode == 0
    name = f"opp-test-{os.getpid()}"
    run_cmd = [ENGINE, "run", "-d", "--name", name, "-p", "127.0.0.1::8480", "-e", "OPP_AUTH=none", "-e", "OPP_CONTACT=t@example.org", tag]
    subprocess.run(run_cmd, check=True, capture_output=True)
    try:
        port = None
        for _ in range(60):
            out = subprocess.run([ENGINE, "port", name, "8480"], capture_output=True, text=True).stdout
            if out.strip():
                port = out.strip().rsplit(":", 1)[1]
                try:
                    if urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2).status == 200:
                        break
                except OSError:
                    pass
            time.sleep(1)
        else:
            pytest.fail(subprocess.run([ENGINE, "logs", name], capture_output=True, text=True).stderr)
        assert urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).status == 200
        assert subprocess.run([ENGINE, "exec", name, "id", "-u"], capture_output=True, text=True).stdout.strip() == "10001"
        assert "quant-internships.yaml" in subprocess.run([ENGINE, "exec", name, "ls", "/config/feeds"], capture_output=True, text=True).stdout
    finally:
        subprocess.run([ENGINE, "rm", "-f", name], capture_output=True)
        subprocess.run([ENGINE, "rmi", "-f", tag], capture_output=True)
