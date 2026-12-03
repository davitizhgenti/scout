"""The container image and the hostd compose app: the Dockerfile, the entrypoint, the compose project, the build and install
scripts. A fake `podman` and `hostctl` record what the scripts ask of them. Set OPP_IMAGE_TESTS=1 to also build and run the
real image (needs podman or docker and network access)."""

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

CONTAINER = REPO / "deploy" / "container"
HOSTD = REPO / "deploy" / "hostd"
DOCKERFILE = (REPO / "Dockerfile").read_text()


class TestDockerfile:
    def stage(self, name):
        parts = re.split(r"^FROM ", DOCKERFILE, flags=re.M)[1:]
        return next(p for p in parts if re.search(rf"\bAS {re.escape(name)}\s*$", p.splitlines()[0]))

    def test_it_has_the_stages_the_scripts_build(self):
        assert re.findall(r"^FROM .* AS ([\w-]+)", DOCKERFILE, flags=re.M) == ["base", "core", "ml-build", "ml"]
        assert "--target core" in (CONTAINER / "build.sh").read_text() and "--target ml" in (CONTAINER / "build.sh").read_text()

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
        assert 'ENTRYPOINT ["opportunity-entrypoint"]' in DOCKERFILE and (CONTAINER / "entrypoint.sh").exists()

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
        assert "deploy/container" not in ignored            # the entrypoint must be in the context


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
            return subprocess.run(["sh", str(CONTAINER / "entrypoint.sh"), *command], env=env, capture_output=True, text=True), config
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
    compose = yaml.safe_load((CONTAINER / "compose.yaml").read_text())

    def test_it_runs_the_three_services_with_the_images_the_build_script_makes(self):
        assert set(self.compose["services"]) == {"solver", "web", "worker"}
        build = (CONTAINER / "build.sh").read_text()
        assert 'PREFIX="localhost/opportunity"' in build and '"$PREFIX:web"' in build and '"$PREFIX:worker"' in build
        assert self.compose["services"]["web"]["image"] == "localhost/opportunity:web"
        assert self.compose["services"]["worker"]["image"] == "localhost/opportunity:worker"

    def test_state_is_in_named_volumes_shared_by_the_web_app_and_the_worker(self):
        assert set(self.compose["volumes"]) == {"config", "data", "models"}
        web, worker = (self.compose["services"][n]["volumes"] for n in ("web", "worker"))
        assert {"config:/config", "data:/data"} <= set(web) and {"config:/config", "data:/data", "models:/models"} <= set(worker)

    def test_the_page_is_open_and_the_contact_address_is_required(self):
        for name in ("web", "worker"):
            env = self.compose["services"][name]["environment"]
            assert env["OPP_AUTH"] == "none" and env["OPP_CONTACT"].startswith("${OPP_CONTACT:?")

    def test_the_worker_reaches_flaresolverr_by_name_and_the_port_is_configurable(self):
        assert self.compose["services"]["worker"]["environment"]["OPP_SOLVER"] == "http://solver:8191/v1"
        assert self.compose["services"]["web"]["ports"] == ["${OPP_PORT:-8480}:8480"]
        assert "ports" not in self.compose["services"]["solver"]               # only the worker reaches it

    def test_the_web_health_check_asks_the_liveness_endpoint(self):
        assert "/healthz" in " ".join(self.compose["services"]["web"]["healthcheck"]["test"])

    def test_the_gpu_marker_turns_into_a_valid_device_request(self):
        text = (CONTAINER / "compose.yaml").read_text()
        assert text.count("# @GPU@") == 1
        with_gpu = yaml.safe_load(text.replace("# @GPU@", "devices:\n      - nvidia.com/gpu=all"))
        assert with_gpu["services"]["worker"]["devices"] == ["nvidia.com/gpu=all"] and "devices" not in with_gpu["services"]["web"]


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


class TestBuildScript:
    def builds(self, machine, *args):
        r = run(machine, CONTAINER / "build.sh", *args)
        assert r.returncode == 0, r.stderr
        return [line.removeprefix("podman ") for line in machine[2].read_text().splitlines() if line.startswith("podman")]

    def test_by_default_it_builds_the_cuda_worker(self, machine):
        web, worker = self.builds(machine)
        assert "--target core" in web and "-t localhost/opportunity:web" in web
        assert "--target ml" in worker and "TORCH_INDEX=https://download.pytorch.org/whl/cu126" in worker and "-t localhost/opportunity:worker" in worker
        assert "--format docker" in web                                         # keeps the health check

    def test_cpu_and_no_ml_variants(self, machine):
        cpu = self.builds(machine, "--cpu")
        assert "--target ml" in cpu[1] and "TORCH_INDEX" not in cpu[1]
        machine[2].write_text("")
        light = self.builds(machine, "--no-ml")
        assert "--target core" in light[1] and "-t localhost/opportunity:worker" in light[1]

    def test_a_different_tag_prefix_and_bad_options(self, machine):
        assert "-t registry.example/opp:web" in self.builds(machine, "--tag-prefix", "registry.example/opp")[0]
        assert run(machine, CONTAINER / "build.sh", "--bogus").returncode == 2


class TestInstallContainer:
    script = HOSTD / "install-container.sh"

    def install(self, machine, *args):
        return run(machine, self.script, "--no-build", *args)

    def test_it_writes_a_valid_compose_app_with_its_file_beside_it(self, machine):
        tmp = machine[0]
        r = self.install(machine, "--contact", "me@example.org", "--port", "9100")
        assert r.returncode == 0, r.stderr
        app = tomllib.loads((tmp / "apps" / "opportunity.toml").read_text())
        assert app["runner"] == {"type": "compose", "file": "opportunity/compose.yaml"}
        assert (tmp / "apps" / app["runner"]["file"]).exists()
        assert app["health"]["http"] == "http://127.0.0.1:9100/healthz" and app["env"]["OPP_PORT"] == "9100"
        assert app["env"]["OPP_CONTACT"] == "{secret:opp-contact}" and app["autostart"] is True and app["restart"] == "always"
        assert "@" not in (tmp / "apps" / "opportunity.toml").read_text()

    def test_hostds_menu_gets_a_status_page_unless_told_not_to(self, machine):
        tmp = machine[0]
        self.install(machine, "--contact", "x@example.org")
        app = tomllib.loads((tmp / "apps" / "opportunity.toml").read_text())
        assert app["status"] == {"url": "http://127.0.0.1:8481/status"}
        compose = yaml.safe_load((tmp / "apps" / "opportunity" / "compose.yaml").read_text())
        status = compose["services"]["status"]
        assert status["image"] == "localhost/opportunity:hostd" and status["ports"] == ["127.0.0.1:8481:8481"]
        assert set(compose["services"]) == {"solver", "web", "worker", "status"}
        self.install(machine, "--contact", "x@example.org", "--no-status")
        assert "status" not in tomllib.loads((tmp / "apps" / "opportunity.toml").read_text())
        assert "status" not in yaml.safe_load((tmp / "apps" / "opportunity" / "compose.yaml").read_text())["services"]

    def test_the_contact_is_a_secret_and_the_app_is_started(self, machine):
        tmp, _, log = machine
        self.install(machine, "--contact", "me@example.org")
        assert (tmp / "secret-opp-contact").read_text() == "me@example.org"
        assert "hostctl restart opportunity" in log.read_text()
        assert "me@example.org" not in (tmp / "apps" / "opportunity.toml").read_text()

    def test_with_gpu_the_worker_asks_for_the_card_and_without_it_does_not(self, machine):
        tmp = machine[0]
        self.install(machine, "--contact", "x@example.org")
        plain = yaml.safe_load((tmp / "apps" / "opportunity" / "compose.yaml").read_text())
        assert "devices" not in plain["services"]["worker"]
        self.install(machine, "--contact", "x@example.org", "--gpu")
        gpu = yaml.safe_load((tmp / "apps" / "opportunity" / "compose.yaml").read_text())
        assert gpu["services"]["worker"]["devices"] == ["nvidia.com/gpu=all"] and "devices" not in gpu["services"]["web"]

    def test_it_warns_when_the_card_cannot_be_used_from_a_rootless_container(self, machine):
        if os.path.exists("/etc/cdi/nvidia.yaml"):
            pytest.skip("this machine has a CDI spec")
        r = self.install(machine, "--contact", "x@example.org", "--gpu")
        assert r.returncode == 0 and "nvidia-ctk cdi generate" in r.stderr and "fall back to the CPU" in r.stderr

    def test_the_build_flags_follow_the_choices(self, machine):
        tmp, _, log = machine
        run(machine, self.script, "--contact", "x@example.org", "--no-start")                      # builds: CPU worker unless --gpu
        run(machine, self.script, "--contact", "x@example.org", "--gpu", "--no-start")
        calls = [line for line in log.read_text().splitlines() if line.startswith("podman")]
        assert any("--target ml" in c and "TORCH_INDEX" not in c for c in calls)                    # the first run
        assert any("TORCH_INDEX=https://download.pytorch.org/whl/cu126" in c for c in calls)        # the --gpu run

    @pytest.mark.parametrize("args, message", [(["--port", "x"], "must be a number"), (["--gpu", "--cpu"], "contradict"), (["--bogus"], "unknown option")])
    def test_bad_options_write_nothing(self, machine, args, message):
        r = self.install(machine, "--contact", "x@example.org", *args)
        assert r.returncode == 2 and message in r.stderr and not (machine[0] / "apps").exists()

    def test_the_first_run_needs_a_contact(self, machine):
        r = self.install(machine)
        assert r.returncode == 2 and "--contact" in r.stderr

    def test_it_is_safe_to_run_twice(self, machine):
        self.install(machine, "--contact", "x@example.org", "--port", "9100")
        before = {p: p.read_text() for p in (machine[0] / "apps").rglob("*") if p.is_file()}
        self.install(machine, "--contact", "x@example.org", "--port", "9100")
        assert {p: p.read_text() for p in (machine[0] / "apps").rglob("*") if p.is_file()} == before


def test_the_scripts_parse_and_are_executable():
    for path in (CONTAINER / "build.sh", CONTAINER / "entrypoint.sh", HOSTD / "install-container.sh"):
        assert os.access(path, os.X_OK), f"{path.name} is not executable"
    for path in (CONTAINER / "build.sh", HOSTD / "install-container.sh"):
        assert subprocess.run(["bash", "-n", str(path)]).returncode == 0
    assert subprocess.run(["sh", "-n", str(CONTAINER / "entrypoint.sh")]).returncode == 0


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
