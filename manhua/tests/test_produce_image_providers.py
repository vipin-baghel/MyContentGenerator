"""The image providers: Replicate, fal.ai and ComfyUI, over recorded HTTP.

Every request goes to an `httpx.MockTransport`; nothing reaches a network.
The request shapes are the vendors' documented ones (Replicate's predictions
API and the cog inputs of SDXL and IP-Adapter SDXL Face; fal's queue API and
the Kontext inputs; ComfyUI's /upload/image, /prompt, /history and /view).
"""

from __future__ import annotations

import io
import json
import random
from pathlib import Path

import httpx
import pytest
from PIL import Image
from tests.conftest import make_script
from tests.test_produce_images_run import illustrator, small
from tests.test_web_edit import stamp_bundle

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import (
    ConfigError,
    DependencyError,
    ProviderAuthError,
    ProviderBadResponse,
    ProviderError,
    ProviderQuotaExceeded,
    ProviderRateLimit,
    ProviderServerError,
)
from mnp_core.models.results import ImageResult, ImageSpec, ReferenceImage
from mnp_produce.bundle_reader import read_bundle
from mnp_produce.config import config_hashes, load_config
from mnp_produce.images import ImagesResult
from mnp_produce.preflight import run_preflight
from mnp_produce.project import Layout
from mnp_produce.providers.image import comfyui, fal, replicate
from mnp_produce.providers.image.base import get_image_provider
from mnp_produce.providers.readiness import IMAGE_PROVIDERS, image_readiness
from mnp_produce.state import fresh_chapters

SCENE = ImageSpec(1344, 768, 30, 6.5, 1234, "sd_xl_base_1.0")
SHEET = ImageSpec(1024, 1024, 45, 7.0, 99, "sd_xl_base_1.0")


def png(width: int, height: int) -> bytes:
    """A noisy image: not one flat colour, so `check_image` keeps it."""
    rng = random.Random(width * height)
    image = Image.new("RGB", (width, height))
    image.putdata(
        [(rng.randrange(256), rng.randrange(256), rng.randrange(256))] * (width * height)
    )
    for x in range(0, width, 7):
        for y in range(0, height, 5):
            image.putpixel((x, y), (rng.randrange(256), 0, rng.randrange(256)))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


@pytest.fixture
def world(tmp_path):
    bundle = read_bundle(stamp_bundle(tmp_path / "stories" / "tale", make_script()))
    return bundle, Layout(tmp_path / "project")


@pytest.fixture
def sheet(tmp_path) -> Path:
    path = tmp_path / "bust.jpg"
    Image.open(io.BytesIO(png(1024, 1024))).save(path, "JPEG")
    return path


def ref(path: Path, cid: str = "hero", weight: float = 0.55) -> ReferenceImage:
    return ReferenceImage(cid, "v1", path, weight)


def client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


class Sleeps(list):
    def __call__(self, seconds: float) -> None:
        self.append(seconds)


# -- Replicate ---------------------------------------------------------------------------


def replicate_provider(handler, sleeps=None, **flags) -> replicate.ReplicateProvider:
    return replicate.ReplicateProvider(
        token="r8_test",
        config=load_config(flags={"image_provider": "replicate", **flags}),
        client=client(handler),
        sleep=sleeps if sleeps is not None else Sleeps(),
    )


def prediction(status: str, **fields) -> dict:
    return {
        "id": "p1",
        "status": status,
        "urls": {
            "get": "https://api.replicate.com/v1/predictions/p1",
            "cancel": "https://api.replicate.com/v1/predictions/p1/cancel",
        },
        **fields,
    }


class TestReplicate:
    def test_an_unreferenced_draw_is_sdxl_at_the_size_asked(self, tmp_path) -> None:
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.method == "POST":
                return httpx.Response(
                    201,
                    json=prediction(
                        "succeeded",
                        output=["https://replicate.delivery/out-0.png"],
                        metrics={"predict_time": 4.0},
                    ),
                )
            return httpx.Response(200, content=png(1344, 768))

        provider = replicate_provider(handler)
        out = tmp_path / "scene.jpg"
        result = provider.generate("a duel", "blurry", SCENE, out)
        create, fetch = seen
        body = json.loads(create.content)
        assert create.url == "https://api.replicate.com/v1/predictions"
        assert create.headers["authorization"] == "Bearer r8_test"
        assert create.headers["prefer"] == "wait=60"
        block = provider.config.image.replicate
        assert body["version"] == block.text_model
        assert body["input"] | {} == {
            "prompt": "a duel",
            "negative_prompt": "blurry",
            "width": 1344,
            "height": 768,
            "num_outputs": 1,
            "scheduler": block.scheduler,
            "num_inference_steps": 30,
            "guidance_scale": 6.5,
            "seed": 1234,
            "refine": "no_refiner",
            "apply_watermark": False,
        }
        # Replicate's file URLs want the token too.
        assert fetch.headers["authorization"] == "Bearer r8_test"
        assert result.cost_usd == pytest.approx(4.0 * block.usd_per_second)
        assert result.model == "stability-ai/sdxl"
        assert (result.width, result.height) == (1344, 768)
        with Image.open(out) as saved:
            assert saved.format == "JPEG"

    def test_a_referenced_draw_is_ip_adapter_on_one_sheet(self, tmp_path, sheet) -> None:
        bodies = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                bodies.append(json.loads(request.content))
                return httpx.Response(
                    201,
                    json=prediction(
                        "succeeded", output=["https://x/out.png"], metrics={"predict_time": 24}
                    ),
                )
            return httpx.Response(200, content=png(1024, 1024))

        provider = replicate_provider(handler)
        result = provider.generate("a duel", "", SCENE, tmp_path / "s.jpg", [ref(sheet)])
        inputs = bodies[0]["input"]
        assert bodies[0]["version"] == provider.config.image.replicate.reference_model
        assert inputs["image"].startswith("data:image/jpeg;base64,")
        assert inputs["scale"] == 0.55
        assert "width" not in inputs and "height" not in inputs
        assert result.refs_applied == ["hero"]
        assert result.model == "lucataco/ip_adapter-sdxl-face"

    def test_two_references_are_refused_not_dropped(self, tmp_path, sheet) -> None:
        provider = replicate_provider(lambda r: httpx.Response(500))
        with pytest.raises(ConfigError, match="at most 1"):
            provider.generate("x", "", SCENE, tmp_path / "s.jpg", [ref(sheet), ref(sheet, "b")])

    def test_a_slow_prediction_is_polled_to_its_end(self, tmp_path) -> None:
        states = iter(["processing", "processing"])
        sleeps = Sleeps()

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(201, json=prediction("starting"))
            if request.url.path.endswith("/p1"):
                state = next(states, None)
                if state:
                    return httpx.Response(200, json=prediction(state))
                return httpx.Response(
                    200,
                    json=prediction(
                        "succeeded", output=["https://x/o.png"], metrics={"predict_time": 2}
                    ),
                )
            return httpx.Response(200, content=png(1344, 768))

        provider = replicate_provider(handler, sleeps)
        provider.generate("x", "", SCENE, tmp_path / "s.jpg")
        assert sleeps == [provider.config.image.replicate.poll_s] * 3

    def test_a_failed_prediction_is_booked_at_the_time_it_ran(self, tmp_path) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                201,
                json=prediction(
                    "failed", error="NSFW content detected", metrics={"predict_time": 3.0}
                ),
            )

        provider = replicate_provider(handler)
        with pytest.raises(ProviderError, match="NSFW") as caught:
            provider.generate("x", "", SCENE, tmp_path / "s.jpg")
        assert type(caught.value) is ProviderError  # permanent: no paid retry
        assert caught.value.usage.cost_usd == pytest.approx(
            3.0 * provider.config.image.replicate.usd_per_second
        )

    def test_a_prediction_that_never_ends_is_cancelled(self, tmp_path) -> None:
        cancelled = []
        sleeps = Sleeps()

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/cancel"):
                cancelled.append(request)
                return httpx.Response(200, json=prediction("canceled"))
            if request.method == "POST":
                return httpx.Response(201, json=prediction("starting"))
            return httpx.Response(200, json=prediction("processing"))

        provider = replicate_provider(handler, sleeps)
        with pytest.raises(ProviderError, match="did not finish") as caught:
            provider.generate("x", "", SCENE, tmp_path / "s.jpg")
        block = provider.config.image.replicate
        assert len(sleeps) == block.timeout_s / block.poll_s  # a count, not a clock
        assert cancelled and caught.value.usage is None  # of unknown cost

    @pytest.mark.parametrize(
        ("status", "error", "words"),
        [
            (401, ProviderAuthError, "REPLICATE_API_TOKEN"),
            (402, ProviderQuotaExceeded, "402"),
            (429, ProviderRateLimit, "429"),
            (503, ProviderServerError, "503"),
            (422, ProviderError, "422"),
        ],
    )
    def test_http_errors_map_onto_the_retry_policy(self, tmp_path, status, error, words):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json={"detail": "nope"}, headers={"retry-after": "7"})

        with pytest.raises(error, match=words) as caught:
            replicate_provider(handler).generate("x", "", SCENE, tmp_path / "s.jpg")
        assert caught.value.usage.cost_usd == 0  # an error answer bills nothing
        if status == 429:
            assert caught.value.retry_after_s == 7

    def test_no_token_no_provider(self, monkeypatch) -> None:
        monkeypatch.delenv("REPLICATE_API_TOKEN", raising=False)
        with pytest.raises(ConfigError, match="REPLICATE_API_TOKEN"):
            get_image_provider("replicate", config=load_config())


# -- fal.ai ------------------------------------------------------------------------------


def fal_provider(handler, sleeps=None) -> fal.FalProvider:
    return fal.FalProvider(
        key="fal-test",
        config=load_config(flags={"image_provider": "fal"}),
        client=client(handler),
        sleep=sleeps if sleeps is not None else Sleeps(),
    )


def fal_queue(submitted: list, *, size=(1392, 752), status=None, error=None):
    """A queue that completes at once, recording each submitted request."""
    queued = {
        "request_id": "q1",
        "status_url": "https://queue.fal.run/fal-ai/flux-pro/requests/q1/status",
        "response_url": "https://queue.fal.run/fal-ai/flux-pro/requests/q1",
        "cancel_url": "https://queue.fal.run/fal-ai/flux-pro/requests/q1/cancel",
    }
    statuses = iter(status or [])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            submitted.append(request)
            return httpx.Response(200, json=queued)
        if request.method == "PUT":
            submitted.append(request)
            return httpx.Response(202, json={"status": "CANCELLATION_REQUESTED"})
        if request.url.path.endswith("/status"):
            state = next(statuses, "COMPLETED")
            body = {"status": state, "request_id": "q1"}
            if error and state == "COMPLETED":
                body["error"] = error
            return httpx.Response(200, json=body)
        if request.url.path.endswith("/q1"):
            return httpx.Response(
                200,
                json={
                    "images": [{"url": "https://fal.media/files/out.jpg"}],
                    "seed": 1234,
                    "prompt": "x",
                    "has_nsfw_concepts": [False],
                },
            )
        return httpx.Response(200, content=png(*size))

    return handler


class TestFal:
    def test_a_sheet_is_kontext_text_to_image_square(self, tmp_path) -> None:
        submitted: list = []
        provider = fal_provider(fal_queue(submitted, size=(1024, 1024)))
        result = provider.generate("hero, bust", "ignored", SHEET, tmp_path / "s.jpg")
        (post,) = submitted
        body = json.loads(post.content)
        assert str(post.url) == "https://queue.fal.run/fal-ai/flux-pro/kontext/text-to-image"
        assert post.headers["authorization"] == "Key fal-test"
        assert body == {
            "prompt": "hero, bust",
            "seed": 99,
            "aspect_ratio": "1:1",
            "guidance_scale": 3.5,
            "num_images": 1,
            "output_format": "jpeg",
            "safety_tolerance": "2",
        }
        assert result.cost_usd == provider.config.image.fal.usd_per_image

    def test_one_reference_is_kontext_with_the_sheet(self, tmp_path, sheet) -> None:
        submitted: list = []
        provider = fal_provider(fal_queue(submitted))
        provider.generate("a duel", "", SCENE, tmp_path / "s.jpg", [ref(sheet)])
        body = json.loads(submitted[0].content)
        assert submitted[0].url.path == "/fal-ai/flux-pro/kontext"
        assert body["image_url"].startswith("data:image/jpeg;base64,")
        assert body["aspect_ratio"] == "16:9"
        assert body["prompt"].startswith(fal.ONE_REFERENCE) and body["prompt"].endswith(
            "a duel"
        )

    def test_two_references_are_kontext_max_multi_at_its_price(self, tmp_path, sheet) -> None:
        submitted: list = []
        provider = fal_provider(fal_queue(submitted))
        result = provider.generate(
            "a duel", "", SCENE, tmp_path / "s.jpg", [ref(sheet), ref(sheet, "rival")]
        )
        body = json.loads(submitted[0].content)
        assert submitted[0].url.path == "/fal-ai/flux-pro/kontext/max/multi"
        assert len(body["image_urls"]) == 2 and "image_url" not in body
        assert result.cost_usd == provider.config.image.fal.usd_per_multi_image
        assert result.refs_applied == ["hero", "rival"]

    def test_the_queue_is_polled_until_completed(self, tmp_path) -> None:
        sleeps = Sleeps()
        provider = fal_provider(fal_queue([], status=["IN_QUEUE", "IN_PROGRESS"]), sleeps)
        provider.generate("x", "", SCENE, tmp_path / "s.jpg")
        assert len(sleeps) == 2

    def test_a_failed_request_is_an_error_billed_nothing(self, tmp_path) -> None:
        provider = fal_provider(fal_queue([], error="runner crashed"))
        with pytest.raises(ProviderError, match="runner crashed") as caught:
            provider.generate("x", "", SCENE, tmp_path / "s.jpg")
        assert caught.value.usage.cost_usd == 0

    def test_a_request_that_never_completes_is_cancelled(self, tmp_path) -> None:
        submitted: list = []
        provider = fal_provider(fal_queue(submitted, status=["IN_QUEUE"] * 10_000))
        with pytest.raises(ProviderError, match="did not complete"):
            provider.generate("x", "", SCENE, tmp_path / "s.jpg")
        assert submitted[-1].method == "PUT"
        assert submitted[-1].url.path.endswith("/cancel")

    def test_bytes_that_are_not_an_image_are_a_bad_response_billed(self, tmp_path) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "fal.media":
                return httpx.Response(200, content=b"<html>gone</html>")
            return fal_queue([])(request)

        provider = fal_provider(handler)
        with pytest.raises(ProviderBadResponse) as caught:
            provider.generate("x", "", SCENE, tmp_path / "s.jpg")
        assert caught.value.usage.cost_usd == provider.config.image.fal.usd_per_image

    @pytest.mark.parametrize(
        ("size", "ratio"),
        [
            ((1344, 768), "16:9"),
            ((1024, 1024), "1:1"),
            ((768, 1344), "9:16"),
            ((900, 600), "3:2"),
        ],
    )
    def test_the_nearest_aspect_ratio(self, size, ratio) -> None:
        assert fal.aspect_ratio(*size) == ratio


# -- ComfyUI -----------------------------------------------------------------------------


def comfy_config(**block):
    cfg = load_config(flags={"image_provider": "comfyui"})
    comfy = cfg.image.comfyui.model_copy(
        update={"checkpoint": "anime_sd15.safetensors", **block}
    )
    image = cfg.image.model_copy(update={"comfyui": comfy})
    return cfg.model_copy(update={"image": image})


def comfy_provider(handler, sleeps=None, **block) -> comfyui.ComfyUIProvider:
    return comfyui.ComfyUIProvider(
        config=comfy_config(**block),
        client=client(handler),
        sleep=sleeps if sleeps is not None else Sleeps(),
    )


def comfy_server(seen: list, *, size=(896, 512), pending=1, history=None, prompt_status=200):
    polls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/system_stats":
            return httpx.Response(200, json={"system": {}, "devices": []})
        if path == "/upload/image":
            name = "mnp_" + request.content.split(b'filename="mnp_')[1].split(b'"')[0].decode()
            return httpx.Response(200, json={"name": name, "subfolder": "", "type": "input"})
        if path == "/prompt":
            if prompt_status != 200:
                return httpx.Response(
                    prompt_status,
                    json={
                        "error": {"type": "prompt_outputs_failed_validation", "message": "bad"},
                        "node_errors": {
                            "1": {
                                "class_type": "CheckpointLoaderSimple",
                                "errors": [{"details": "ckpt_name: 'x' not in list"}],
                            }
                        },
                    },
                )
            return httpx.Response(
                200, json={"prompt_id": "pid", "number": 1, "node_errors": {}}
            )
        if path == "/history/pid":
            polls["n"] += 1
            if polls["n"] <= pending:
                return httpx.Response(200, json={})
            entry = history or {
                "status": {"status_str": "success", "completed": True, "messages": []},
                "outputs": {
                    "9": {
                        "images": [
                            {"filename": "mnp_00001_.png", "subfolder": "", "type": "output"}
                        ]
                    }
                },
            }
            return httpx.Response(200, json={"pid": entry})
        if path == "/view":
            return httpx.Response(200, content=png(*size))
        if path == "/interrupt":
            return httpx.Response(200)
        return httpx.Response(404)

    return handler


class TestComfyUI:
    @pytest.mark.parametrize(
        ("asked", "rendered"),
        [((1344, 768), (896, 512)), ((1024, 1024), (640, 640)), ((512, 512), (512, 512))],
    )
    def test_the_render_size_keeps_the_aspect_under_the_pixel_budget(self, asked, rendered):
        assert comfyui.render_size(*asked, 458752) == rendered

    def test_an_unreferenced_graph_has_no_ipadapter_node(self) -> None:
        nodes = comfyui.graph(
            checkpoint="c.safetensors",
            prompt="p",
            negative="n",
            width=512,
            height=512,
            steps=20,
            cfg=6.0,
            seed=7,
            sampler="euler",
            scheduler="normal",
            preset="PLUS FACE (portraits)",
        )
        classes = {node["class_type"] for node in nodes.values()}
        assert not any(c.startswith("IPAdapter") for c in classes)
        assert nodes["7"]["inputs"]["model"] == ["1", 0]
        assert nodes["9"]["class_type"] == "SaveImage"

    def test_references_chain_one_ipadapter_each(self) -> None:
        nodes = comfyui.graph(
            checkpoint="c.safetensors",
            prompt="p",
            negative="n",
            width=896,
            height=512,
            steps=20,
            cfg=6.0,
            seed=7,
            sampler="euler",
            scheduler="normal",
            preset="PLUS FACE (portraits)",
            references=[("a.jpg", 0.4), ("b.jpg", 0.4)],
        )
        assert nodes["10"]["inputs"] == {"model": ["1", 0], "preset": "PLUS FACE (portraits)"}
        assert nodes["30"]["inputs"]["model"] == ["10", 0]
        assert nodes["31"]["inputs"]["model"] == ["30", 0]
        assert nodes["31"]["inputs"]["image"] == ["21", 0]
        assert nodes["21"]["inputs"] == {"image": "b.jpg"}
        assert nodes["30"]["inputs"]["weight"] == 0.4
        assert nodes["7"]["inputs"]["model"] == ["31", 0]

    def test_the_reference_starts_after_the_composition(self, tmp_path, sheet) -> None:
        """`ipadapter_start_at` leaves the first steps to the prompt: the
        reference sets the face, not the pose."""
        seen: list = []
        provider = comfy_provider(comfy_server(seen), ipadapter_start_at=0.3)
        provider.generate("a duel", "", SCENE, tmp_path / "s.jpg", [ref(sheet)])
        queued = json.loads(next(r for r in seen if r.url.path == "/prompt").content)
        apply = queued["prompt"]["30"]["inputs"]
        assert apply["start_at"] == 0.3 and apply["end_at"] == 1.0
        assert apply["weight_type"] == "linear"
        assert provider.prompt_weights is True

    def test_the_checkpoints_own_tags_close_both_prompts(self, tmp_path) -> None:
        seen: list = []
        provider = comfy_provider(
            comfy_server(seen),
            positive_suffix="masterpiece, absurdres",
            negative_suffix="lowres",
        )
        provider.generate("a duel", "blurry", SCENE, tmp_path / "s.jpg")
        nodes = json.loads(next(r for r in seen if r.url.path == "/prompt").content)["prompt"]
        assert nodes["4"]["inputs"]["text"] == "a duel, masterpiece, absurdres"
        assert nodes["5"]["inputs"]["text"] == "blurry, lowres"

    def test_the_default_is_sd15_rendered_small(self) -> None:
        """SDXL was tried as the default and put back: it lost the scenes'
        action. SD1.5 renders within its pixel budget and is upscaled."""
        cfg = load_config()
        block = cfg.image.comfyui
        assert block.checkpoint == "Counterfeit-V3.0_fix_fp16.safetensors"
        assert block.sampler == "dpmpp_2m" and block.scheduler == "karras"
        assert not block.positive_suffix and not block.negative_suffix
        assert comfyui.render_size(cfg.image.width, cfg.image.height, block.max_pixels) == (
            896,
            512,
        )
        from mnp_produce.providers.image import comfyui_setup

        assert comfyui_setup.MODELS[0].name == block.checkpoint
        assert any(m.name.startswith("animagine") for m in comfyui_setup.SDXL_MODELS)

    def test_a_reference_that_ends_before_it_starts_is_refused(self, tmp_path) -> None:
        path = tmp_path / "c.yaml"
        path.write_text(
            "image: {comfyui: {ipadapter_start_at: 0.8, ipadapter_end_at: 0.5}}\n",
            encoding="utf-8",
        )
        with pytest.raises(ConfigError, match="ipadapter_start_at must be below"):
            load_config(path)

    def test_a_draw_uploads_queues_polls_and_resizes(self, tmp_path, sheet) -> None:
        seen: list = []
        sleeps = Sleeps()
        # A small pixel budget (an SD1.5 checkpoint's), so the draw is resized.
        provider = comfy_provider(
            comfy_server(seen),
            sleeps,
            max_pixels=458752,
            positive_suffix="",
            negative_suffix="",
        )
        out = tmp_path / "scene.jpg"
        result = provider.generate("a duel", "blurry", SCENE, out, [ref(sheet)])
        paths = [r.url.path for r in seen]
        assert paths == [
            "/system_stats",  # asked once, before the first draw
            "/upload/image",
            "/prompt",
            "/history/pid",
            "/history/pid",
            "/view",
        ]
        queued = json.loads(seen[2].content)
        nodes = queued["prompt"]
        assert nodes["1"]["inputs"]["ckpt_name"] == "anime_sd15.safetensors"
        assert nodes["6"]["inputs"] | {} == {"width": 896, "height": 512, "batch_size": 1}
        assert nodes["20"]["inputs"]["image"].startswith("mnp_")
        assert nodes["4"]["inputs"]["text"] == "a duel"
        assert queued["client_id"]
        assert dict(seen[5].url.params) == {
            "filename": "mnp_00001_.png",
            "subfolder": "",
            "type": "output",
        }
        assert sleeps == [provider.config.image.comfyui.poll_s]
        assert (result.width, result.height) == (1344, 768) and result.cost_usd == 0
        with Image.open(out) as saved:
            assert saved.size == (1344, 768)

    def test_a_refused_graph_is_a_config_error_with_its_reasons(self, tmp_path) -> None:
        provider = comfy_provider(comfy_server([], prompt_status=400))
        with pytest.raises(ConfigError, match="ckpt_name: 'x' not in list"):
            provider.generate("x", "", SCENE, tmp_path / "s.jpg")

    def test_a_failed_execution_is_that_images_error(self, tmp_path) -> None:
        history = {
            "status": {
                "status_str": "error",
                "completed": False,
                "messages": [
                    ["execution_start", {"prompt_id": "pid"}],
                    [
                        "execution_error",
                        {
                            "node_type": "KSampler",
                            "exception_message": "CUDA out of memory.",
                        },
                    ],
                ],
            },
            "outputs": {},
        }
        provider = comfy_provider(comfy_server([], history=history))
        with pytest.raises(ProviderError, match="KSampler: CUDA out of memory") as caught:
            provider.generate("x", "", SCENE, tmp_path / "s.jpg")
        assert caught.value.usage.cost_usd == 0

    def test_a_server_that_does_not_answer_stops_the_stage(self, tmp_path) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        provider = comfy_provider(handler)
        with pytest.raises(DependencyError, match=r"127\.0\.0\.1:8188"):
            provider.generate("x", "", SCENE, tmp_path / "s.jpg")

    def test_a_draw_that_never_finishes_is_interrupted(self, tmp_path) -> None:
        seen: list = []
        provider = comfy_provider(comfy_server(seen, pending=10_000), poll_s=1, timeout_s=30)
        with pytest.raises(ProviderError, match="did not finish"):
            provider.generate("x", "", SCENE, tmp_path / "s.jpg")
        assert seen[-1].url.path == "/interrupt"
        assert sum(r.url.path == "/history/pid" for r in seen) == 30


# -- readiness, settings, the stage ------------------------------------------------------


class TestReadiness:
    def test_every_built_provider_is_offered(self) -> None:
        assert IMAGE_PROVIDERS == ("placeholder", "replicate", "fal", "comfyui", "manual")

    @pytest.mark.parametrize(
        ("name", "key"), [("replicate", "REPLICATE_API_TOKEN"), ("fal", "FAL_KEY")]
    )
    def test_a_paid_provider_needs_its_key(self, monkeypatch, name, key) -> None:
        monkeypatch.delenv(key, raising=False)
        found = image_readiness(name)
        assert not found.ready and key in found.detail
        monkeypatch.setenv(key, "secret-value-123")
        found = image_readiness(name)
        assert found.ready and "secret-value-123" not in found.detail

    def test_comfyui_needs_a_checkpoint(self) -> None:
        cfg = comfy_config(checkpoint="")
        found = image_readiness("comfyui", config=cfg)
        assert not found.ready and "checkpoint" in found.detail

    def test_a_remote_comfyui_is_asked_at_the_first_image(self) -> None:
        found = image_readiness("comfyui", config=comfy_config(base_url="http://gpu-box:8188"))
        assert found.ready and "anime_sd15.safetensors" in found.detail

    def test_what_is_hashed_is_what_is_drawn(self) -> None:
        base = load_config(flags={"image_provider": "replicate"})
        image = config_hashes(base)["image"]
        slower = base.image.replicate.model_copy(update={"poll_s": 9, "usd_per_second": 1.0})
        same = base.model_copy(
            update={"image": base.image.model_copy(update={"replicate": slower})}
        )
        assert config_hashes(same)["image"] == image
        other = base.image.replicate.model_copy(update={"text_model": "someone/else:abc"})
        moved = base.model_copy(
            update={"image": base.image.model_copy(update={"replicate": other})}
        )
        assert config_hashes(moved)["image"] != image
        # Another provider's block moves nothing for the placeholder.
        placeholder = load_config()
        changed = placeholder.model_copy(
            update={"image": placeholder.image.model_copy(update={"replicate": other})}
        )
        assert config_hashes(changed)["image"] == config_hashes(placeholder)["image"]

    def test_too_many_references_wanted_is_a_warning(self, tmp_path, monkeypatch) -> None:
        from tests.test_produce_foundation import solo

        monkeypatch.setenv("REPLICATE_API_TOKEN", "r8_secret_value")
        found = run_preflight(
            solo(tmp_path),
            load_config(flags={"image_provider": "replicate"}),
            stages=("images",),
            project_dir=tmp_path,
        )
        refs = next(c for c in found.checks if c.name == "references")
        assert not refs.ok and not refs.fatal
        assert "most prominent character" in refs.detail


class FlakyProvider:
    """Fails as told, then draws a card through the placeholder."""

    name = "flaky"
    supports_reference_images = True
    max_reference_images = 1

    def __init__(self, failures: list[Exception]) -> None:
        self.failures = failures
        self.calls = 0
        self.inner = get_image_provider("placeholder")

    def generate(self, prompt, negative, spec, out_path, references=()) -> ImageResult:
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return self.inner.generate(prompt, negative, spec, out_path, references)


NO_WAIT = "retry: {initial_wait_s: 0, max_wait_s: 0, jitter_s: 0}\n"


class TestTheStage:
    def stage(self, world, tmp_path, provider):
        art = illustrator(world, small(tmp_path, NO_WAIT))
        art.provider = provider
        return art

    def test_a_transient_failure_is_retried_and_booked(self, world, tmp_path) -> None:
        bundle, _ = world
        provider = FlakyProvider([ProviderServerError("503", usage=None)])
        art = self.stage(world, tmp_path, provider)
        art.costs = CostTracker()
        chapter = bundle.script.chapters[0]
        result = ImagesResult()
        art.draw_chapter(chapter, fresh_chapters(bundle.script)[chapter.chapter_id], result)
        assert not result.failed and result.drawn == len(chapter.scenes)
        assert art.costs.failed_calls == 1

    def test_a_reply_that_is_not_an_image_is_tried_once_more(self, world, tmp_path) -> None:
        provider = FlakyProvider([ProviderBadResponse("junk")] * 5)
        art = self.stage(world, tmp_path, provider)
        out = tmp_path / "x.jpg"
        with pytest.raises(ProviderError, match="junk") as caught:
            art._generate("p", "n", SCENE, out, [], "images")
        assert not isinstance(caught.value, ProviderBadResponse)
        assert provider.calls == 2

    def test_references_are_cut_to_what_the_provider_takes(self, world, tmp_path) -> None:
        bundle, _ = world
        art = illustrator(world, small(tmp_path))
        art.draw_sheets(ImagesResult())
        drawn = sorted({cid for cid, _v, view in art.sheets if view == "bust"})
        assert len(drawn) >= 2
        chapter = bundle.script.chapters[0]
        crowded = chapter.scenes[0].model_copy(update={"characters_in_scene": drawn[:2]})
        conditioning = art.config.characters.conditioning
        both = art.references(crowded, chapter.chapter_id)
        assert len(both) == 2 and {r.weight for r in both} == {
            conditioning.weight_multi_character
        }
        art.provider = FlakyProvider([])  # takes one reference
        (only,) = art.references(crowded, chapter.chapter_id)
        assert only.character_id == both[0].character_id  # the most prominent
        assert only.weight == conditioning.weight  # a lone reference's weight

    def test_a_local_server_draws_one_at_a_time(self, world, tmp_path) -> None:
        from mnp_produce.images import Illustrator

        bundle, layout = world
        cfg = small(tmp_path)
        assert illustrator(world, cfg).workers == cfg.concurrency.image_workers
        local = Illustrator(
            comfy_provider(lambda r: httpx.Response(500)),
            layout=layout,
            script=bundle.script,
            manifest=bundle.manifest,
            config=cfg,
            costs=CostTracker(),
        )
        assert local.workers == 1
