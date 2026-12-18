"""The one-time installs: the resumable downloader, the managed ComfyUI
(install, status, start and stop), readiness naming the install that makes a
provider ready, and the CLI commands the web's buttons run. Every download is
recorded (`httpx.MockTransport`); nothing reaches a network or starts a real
ComfyUI (conftest's `_no_local_comfyui` keeps this machine's away)."""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from mnp_core.infra.errors import ConfigError, DependencyError
from mnp_produce import downloads
from mnp_produce.cli import app
from mnp_produce.config import load_config
from mnp_produce.downloads import Remote, fetch
from mnp_produce.providers import readiness
from mnp_produce.providers.image import comfyui_setup as setup
from mnp_produce.providers.image.comfyui import ComfyUIProvider
from mnp_produce.providers.readiness import image_readiness, tts_readiness

runner = CliRunner()


def mock(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# -- the downloader ----------------------------------------------------------------------


class TestFetch:
    def test_a_whole_file_is_checked_and_renamed_into_place(self, tmp_path) -> None:
        data = b"x" * 3_000_000
        client = mock(lambda r: httpx.Response(200, content=data))
        seen = []
        target = tmp_path / "m.safetensors"
        fetch(
            Remote("https://h/m", len(data), sha(data)),
            target,
            label="m",
            progress=lambda *a: seen.append(a),
            client=client,
        )
        assert target.read_bytes() == data
        assert not (tmp_path / "m.safetensors.part").exists()
        assert seen[-1] == ("m", 2, 2), "whole megabytes, ending at the total"

    def test_a_broken_download_resumes_with_a_range(self, tmp_path) -> None:
        data = bytes(range(256)) * 8000
        target = tmp_path / "m.bin"
        (tmp_path / "m.bin.part").write_bytes(data[:500_000])
        ranges = []

        def handler(request: httpx.Request) -> httpx.Response:
            ranges.append(request.headers.get("range"))
            start = int(request.headers["range"].split("=")[1].rstrip("-"))
            return httpx.Response(206, content=data[start:])

        fetch(
            Remote("https://h/m", len(data), sha(data)), target, label="m", client=mock(handler)
        )
        assert ranges == ["bytes=500000-"]
        assert target.read_bytes() == data

    def test_a_server_that_ignores_the_range_starts_over(self, tmp_path) -> None:
        data = b"y" * 100_000
        (tmp_path / "m.bin.part").write_bytes(b"stale" * 100)
        client = mock(lambda r: httpx.Response(200, content=data))
        fetch(Remote("https://h/m", len(data)), tmp_path / "m.bin", label="m", client=client)
        assert (tmp_path / "m.bin").read_bytes() == data

    def test_a_file_that_does_not_match_its_hash_is_refused_and_removed(self, tmp_path) -> None:
        client = mock(lambda r: httpx.Response(200, content=b"tampered"))
        with pytest.raises(ConfigError, match="SHA-256"):
            fetch(
                Remote("https://h/m", 8, sha(b"original")),
                tmp_path / "m.bin",
                label="m",
                client=client,
            )
        assert not (tmp_path / "m.bin").exists()
        assert not (tmp_path / "m.bin.part").exists()

    def test_a_short_file_is_refused(self, tmp_path) -> None:
        client = mock(lambda r: httpx.Response(200, content=b"short"))
        with pytest.raises(ConfigError, match="expected 100"):
            fetch(Remote("https://h/m", 100), tmp_path / "m.bin", label="m", client=client)

    def test_a_file_already_whole_is_not_fetched(self, tmp_path) -> None:
        target = tmp_path / "m.bin"
        target.write_bytes(b"z" * 10)
        client = mock(lambda r: pytest.fail("fetched a whole file"))
        assert fetch(Remote("https://h/m", 10, "0" * 64), target, label="m", client=client)

    def test_a_stream_that_keeps_breaking_gives_up(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(downloads, "RESUMES", 2)

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadError("reset", request=request)

        with pytest.raises(ConfigError, match="kept breaking off"):
            fetch(Remote("https://h/m", 10), tmp_path / "m", label="m", client=mock(handler))


# -- the managed install -----------------------------------------------------------------


def fake_portable(root: Path) -> None:
    """What the unpacked archive leaves: the embedded Python and ComfyUI."""
    portable = root / setup.PORTABLE
    (portable / "python_embeded").mkdir(parents=True)
    (portable / "python_embeded" / "python.exe").write_bytes(b"")
    (portable / "ComfyUI").mkdir()
    (portable / "ComfyUI" / "main.py").write_text("", encoding="utf-8")


def nodes_zip() -> bytes:
    import io

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr("ComfyUI_IPAdapter_plus-main/__init__.py", "")
        bundle.writestr("ComfyUI_IPAdapter_plus-main/IPAdapterPlus.py", "")
    return buffer.getvalue()


@pytest.fixture
def tiny_models(monkeypatch):
    """The three models, a few bytes each, with their real names."""
    small = []
    for model in setup.MODELS:
        body = model.name.encode()
        small.append(
            setup.Model(
                model.folder, model.name, Remote(model.remote.url, len(body), sha(body))
            )
        )
    monkeypatch.setattr(setup, "MODELS", tuple(small))
    return {m.remote.url: m.name.encode() for m in small}


@pytest.fixture
def windows_with_nvidia(monkeypatch):
    monkeypatch.setattr(setup.sys, "platform", "win32")
    monkeypatch.setattr(setup, "_has_nvidia", lambda: True)
    monkeypatch.setattr(setup, "_free_gb", lambda where: 500.0)


def release_json() -> dict:
    return {
        "tag_name": "v9.9.9",
        "assets": [
            {
                "name": "ComfyUI_windows_portable_amd.7z",
                "size": 1,
                "browser_download_url": "https://github.com/x/amd.7z",
            },
            {
                "name": setup.ASSET,
                "size": 7,
                "digest": "sha256:" + sha(b"archive"),
                "browser_download_url": "https://github.com/x/nvidia.7z",
            },
        ],
    }


class TestInstall:
    def test_the_shared_local_ai_folder_holds_every_tool(self, tmp_path, monkeypatch):
        """`MNP_LOCAL_AI_DIR` names one folder outside any project, shared by
        every project: ComfyUI and Kokoro each live in their own folder in it;
        unset, the user cache. (conftest clears it, and moves the ComfyUI
        install to a temp folder, for every other test.)"""
        from mnp_produce import localdirs
        from mnp_produce.providers.tts import kokoro

        monkeypatch.setenv("MNP_LOCAL_AI_DIR", str(tmp_path / "AI"))
        assert localdirs.tool_dir("comfyui") == tmp_path / "AI" / "comfyui"
        assert kokoro.default_model_dir() == tmp_path / "AI" / "kokoro"
        monkeypatch.delenv("MNP_LOCAL_AI_DIR")
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "cache"))
        assert localdirs.tool_dir("comfyui") == tmp_path / "cache" / "mnp-produce" / "comfyui"
        assert kokoro.default_model_dir() == tmp_path / "cache" / "mnp-produce" / "kokoro"

    def test_a_tools_own_setting_still_wins(self, tmp_path, monkeypatch) -> None:
        from mnp_produce.providers.tts import kokoro

        monkeypatch.setenv("MNP_LOCAL_AI_DIR", str(tmp_path / "AI"))
        path = tmp_path / "c.yaml"
        path.write_text(
            f"image: {{comfyui: {{install_dir: '{(tmp_path / 'mine').as_posix()}'}}}}\n"
            f"tts: {{kokoro: {{model_dir: '{(tmp_path / 'voices').as_posix()}'}}}}\n",
            encoding="utf-8",
        )
        cfg = load_config(path)
        assert setup.install_dir(cfg) == tmp_path / "mine"
        assert kokoro.model_dir(cfg) == tmp_path / "voices"

    def test_status_reads_what_is_there(self) -> None:
        found = setup.status(load_config())
        assert not found.installed
        assert found.missing()[:2] == ["ComfyUI", setup.NODES]
        assert found.as_dict()["root"] == str(setup.default_install_dir())

    def test_the_whole_install_downloads_unpacks_and_checks(
        self, tiny_models, windows_with_nvidia, monkeypatch
    ) -> None:
        unpacked = []

        def unpack(archive: Path, into: Path) -> None:
            assert archive.read_bytes() == b"archive"
            unpacked.append(archive.name)
            fake_portable(into)

        monkeypatch.setattr(setup, "unpack_7z", unpack)
        asked = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            asked.append(url)
            if url == setup.RELEASES:
                return httpx.Response(200, json=release_json())
            if url == "https://github.com/x/nvidia.7z":
                return httpx.Response(200, content=b"archive")
            if url == setup.NODES_ZIP:
                return httpx.Response(200, content=nodes_zip())
            return httpx.Response(200, content=tiny_models[url])

        events = []
        found = setup.install(
            load_config(), report=lambda e, f: events.append((e, f)), client=mock(handler)
        )
        assert found.installed, found.missing()
        assert unpacked == [setup.ASSET]
        assert "https://github.com/x/amd.7z" not in asked, "the NVIDIA build only"
        root = setup.default_install_dir()
        assert not (root / ".downloads").exists(), "the archive is deleted once unpacked"
        assert (root / "release.txt").read_text(encoding="utf-8").strip() == "v9.9.9"
        clip = (
            setup.models_dir(root)
            / "clip_vision"
            / "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors"
        )
        assert clip.is_file(), "the encoder under the name the Unified Loader looks for"
        stages = [f["stage"] for e, f in events if e == "stage"]
        assert stages[:2] == ["download", "unpack"] and "models" in stages
        assert any(e == "progress" and f["stage"] == "models" for e, f in events)
        # Run again: everything is in place, nothing is fetched.
        again = setup.install(load_config(), client=mock(lambda r: pytest.fail(str(r.url))))
        assert again.installed

    def test_an_install_that_stopped_finishes_what_is_missing(
        self, tiny_models, windows_with_nvidia
    ) -> None:
        fake_portable(setup.default_install_dir())

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            assert url != setup.RELEASES, "ComfyUI is already unpacked"
            if url == setup.NODES_ZIP:
                return httpx.Response(200, content=nodes_zip())
            return httpx.Response(200, content=tiny_models[url])

        assert setup.install(load_config(), client=mock(handler)).installed

    def test_only_windows_with_an_nvidia_gpu(self, monkeypatch) -> None:
        monkeypatch.setattr(setup.sys, "platform", "linux")
        with pytest.raises(ConfigError, match="Windows's portable build"):
            setup.preflight(load_config())
        monkeypatch.setattr(setup.sys, "platform", "win32")
        monkeypatch.setattr(setup, "_has_nvidia", lambda: False)
        with pytest.raises(ConfigError, match="NVIDIA"):
            setup.preflight(load_config())

    def test_too_little_disk_is_refused_before_anything(self, windows_with_nvidia, monkeypatch):
        monkeypatch.setattr(setup, "_free_gb", lambda where: 3.0)
        with pytest.raises(ConfigError, match=r"16 GB is needed.*3\.0 GB is free"):
            setup.install(load_config(), client=mock(lambda r: pytest.fail("fetched")))

    def test_a_release_without_the_nvidia_build_is_said(self) -> None:
        bare = {"tag_name": "v1", "assets": [{"name": "other.7z", "size": 1}]}
        with pytest.raises(ConfigError, match=r"no ComfyUI_windows_portable_nvidia.7z"):
            setup.latest_release(mock(lambda r: httpx.Response(200, json=bare)))

    def test_the_release_names_its_hash(self) -> None:
        tag, remote = setup.latest_release(
            mock(lambda r: httpx.Response(200, json=release_json()))
        )
        assert tag == "v9.9.9" and remote.sha256 == sha(b"archive") and remote.size == 7


# -- starting and stopping it ------------------------------------------------------------


class TestManagedServer:
    def test_only_an_install_at_this_machines_address_is_started(self) -> None:
        cfg = load_config()
        assert not setup.ManagedServer(cfg).available(), "nothing installed"
        fake_portable(setup.default_install_dir())
        assert setup.ManagedServer(cfg).available()
        remote = cfg.image.comfyui.model_copy(update={"base_url": "http://gpu-box:8188"})
        far = cfg.model_copy(update={"image": cfg.image.model_copy(update={"comfyui": remote})})
        assert not setup.ManagedServer(far).available()
        off = cfg.image.comfyui.model_copy(update={"autostart": False})
        manual = cfg.model_copy(update={"image": cfg.image.model_copy(update={"comfyui": off})})
        assert not setup.ManagedServer(manual).available()

    def test_it_is_started_waited_for_and_stopped(self, monkeypatch) -> None:
        root = setup.default_install_dir()
        fake_portable(root)
        launched = {}

        class Process:
            pid = 4242
            returncode = None

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                self.returncode = 0

            def terminate(self):
                self.returncode = 0

            def kill(self):
                self.returncode = -9

        def popen(argv, **kw):
            launched["argv"], launched["cwd"] = argv, kw["cwd"]
            return Process()

        killed = []
        monkeypatch.setattr(setup.subprocess, "Popen", popen)
        monkeypatch.setattr(setup.subprocess, "run", lambda argv, **kw: killed.append(argv))
        answers = iter([False, False, True])
        server = setup.ManagedServer(load_config())
        sleeps = []
        server.start(lambda: next(answers), sleeps.append)
        argv = launched["argv"]
        assert argv[0].endswith("python.exe") and argv[1:3] == [
            "-s",
            str(Path("ComfyUI/main.py")),
        ]
        assert "--disable-auto-launch" in argv and argv[-2:] == ["--port", "8188"]
        assert launched["cwd"] == root / setup.PORTABLE
        assert sleeps == [1.0, 1.0], "asked a counted number of times"
        server.stop()
        if sys.platform == "win32":
            assert killed and killed[0][:3] == ["taskkill", "/PID", "4242"]

    def test_a_server_that_dies_while_starting_is_said(self, monkeypatch) -> None:
        fake_portable(setup.default_install_dir())

        class Dead:
            pid, returncode = 1, 3

            def poll(self):
                return 3

        monkeypatch.setattr(setup.subprocess, "Popen", lambda argv, **kw: Dead())
        with pytest.raises(DependencyError, match=r"exited \(3\) while starting"):
            setup.ManagedServer(load_config()).start(lambda: False, lambda s: None)

    def test_the_provider_starts_it_when_nothing_answers_and_stops_it(self, monkeypatch):
        fake_portable(setup.default_install_dir())
        started, stopped = [], []
        monkeypatch.setattr(
            setup.ManagedServer, "start", lambda self, ask, sleep: started.append(1)
        )
        monkeypatch.setattr(setup.ManagedServer, "stop", lambda self: stopped.append(1))

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        provider = ComfyUIProvider(config=load_config(), client=mock(handler))
        provider._ensure_server()
        provider._ensure_server()
        assert started == [1], "once"
        provider.close()
        assert stopped == [1]


# -- readiness and the CLI ---------------------------------------------------------------


class TestReadiness:
    def test_comfyui_not_installed_offers_its_install(self) -> None:
        found = image_readiness("comfyui", config=load_config())
        assert not found.ready
        assert found.install == "comfyui-install" and found.install_label == "Install ComfyUI"
        assert "6.8 GB" in found.install_note

    def test_installed_it_is_ready_and_starts_itself(self, tiny_models) -> None:
        root = setup.default_install_dir()
        fake_portable(root)
        (root / setup.PORTABLE / "ComfyUI" / "custom_nodes" / setup.NODES).mkdir(parents=True)
        (
            root / setup.PORTABLE / "ComfyUI" / "custom_nodes" / setup.NODES / "__init__.py"
        ).touch()
        for model in setup.MODELS:
            path = setup.models_dir(root) / model.folder / model.name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(model.name.encode())
        found = image_readiness("comfyui", config=load_config())
        assert found.ready and found.install is None
        assert "started when a production needs it" in found.detail

    def test_a_server_already_answering_here_is_ready(self, monkeypatch) -> None:
        monkeypatch.setattr(readiness, "_answers", lambda url: True)
        assert image_readiness("comfyui", config=load_config()).ready

    def test_kokoro_without_its_model_offers_the_download(self, monkeypatch) -> None:
        from mnp_produce.providers.tts import kokoro

        monkeypatch.setattr(readiness, "_installed", lambda module: True)
        monkeypatch.setattr(kokoro, "missing_files", lambda directory: ["kokoro-v1.0.onnx"])
        found = tts_readiness("kokoro", config=load_config())
        assert not found.ready and found.install == "kokoro-download"
        assert found.install_label == "Download Kokoro's model"

    def test_providers_json_carries_the_install(self) -> None:
        result = runner.invoke(app, ["providers", "--json"])
        assert result.exit_code == 0, result.output
        comfy = next(
            p for p in json.loads(result.stdout)["image"]["providers"] if p["name"] == "comfyui"
        )
        assert comfy["install"] == "comfyui-install" and comfy["built"] is True


class TestCommands:
    def test_comfyui_status_json(self) -> None:
        result = runner.invoke(app, ["comfyui-status", "--json"])
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        assert doc["installed"] is False and "ComfyUI" in doc["missing"]

    def test_comfyui_install_events_under_log_json(self, monkeypatch, capsys) -> None:
        def install(cfg, report, client=None):
            report("stage", {"stage": "download", "status": "running"})
            report(
                "progress",
                {"stage": "download", "detail": "ComfyUI", "done": 5, "in_scope": 10},
            )
            return setup.status(cfg)

        monkeypatch.setattr(setup, "install", install)
        result = runner.invoke(app, ["comfyui-install", "--log-json"])
        assert result.exit_code == 0, result.output
        names = [
            json.loads(line)["event"]
            for line in result.stderr.splitlines()
            if line.startswith("{")
        ]
        assert names[0] == "run.start" and names[-1] == "run.finish"
        assert "progress" in names

    def test_a_refused_install_is_a_run_error(self, monkeypatch) -> None:
        def install(cfg, report, client=None):
            raise ConfigError("no NVIDIA GPU driver found")

        monkeypatch.setattr(setup, "install", install)
        result = runner.invoke(app, ["comfyui-install", "--log-json"])
        assert result.exit_code == 2
        events = [
            json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")
        ]
        error = next(e for e in events if e["event"] == "run.error")
        assert error["error"] == "ConfigError" and "NVIDIA" in error["detail"]
        assert error["exit_code"] == 2
