"""FastAPI application factory. PRD 12.2, 12.8.

Server-rendered Jinja2 with HTMX for partial updates: no build step, and no
second copy of the bundle schema in another language to drift from the first.
"""

from __future__ import annotations

import base64
import binascii
import secrets
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import jinja2
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from mnp_core.infra.redaction import Redactor
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mnp_web import __version__
from mnp_web.commands import RequestError
from mnp_web.library import Library
from mnp_web.producecli import ProduceCLI
from mnp_web.reviews import Reviews
from mnp_web.runs import Supervisor
from mnp_web.settings import WebSettings, is_loopback, load_settings
from mnp_web.storycli import StoryCLI, StoryCLIError

PACKAGE_DIR = Path(__file__).parent
TEMPLATES_DIR = PACKAGE_DIR / "templates"
STATIC_DIR = PACKAGE_DIR / "static"


class BasicAuth:
    """HTTP Basic over every route when a password is configured.

    Basic rather than a login form because a browser prompts for it natively
    and there is one operator. It is required whenever the server binds
    anything but loopback (PRD 3.5), and honoured on loopback too if set.
    """

    def __init__(self, app: ASGIApp, *, username: str, password: str) -> None:
        self.app = app
        self._expected = f"{username}:{password}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._authorised(scope):
            await self.app(scope, receive, send)
            return
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"www-authenticate", b'Basic realm="mnp-web", charset="UTF-8"'),
                    (b"content-type", b"text/plain; charset=utf-8"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b"authentication required"})

    def _authorised(self, scope: Scope) -> bool:
        header = dict(scope.get("headers") or []).get(b"authorization", b"")
        scheme, _, encoded = header.partition(b" ")
        if scheme.lower() != b"basic":
            return False
        try:
            given = base64.b64decode(encoded.strip(), validate=True)
        except (binascii.Error, ValueError):
            return False
        return secrets.compare_digest(given, self._expected)


#: Methods that change nothing here.
_READS = frozenset({"GET", "HEAD", "OPTIONS"})


class CrossSiteGuard:
    """Refuse what another web page could make the operator's browser send.

    A server on 127.0.0.1 is reachable from every page the operator has
    open. Such a page cannot read the answers, but it can send requests: a
    `no-cors` POST reaches `/api/runs` with a confirmation and a ceiling of the
    page's choosing, or stops a run. Two checks close that (PRD 12.6):

    * **Host**, when bound to loopback: only a loopback name is answered. A
      DNS-rebinding page reaches this port under its own hostname, which to
      the browser is same-origin, so the next check would not see it.
    * **Origin**, on anything but a read: a browser says which page sent a
      request (`Sec-Fetch-Site`, `Origin`), and only this server's own is
      accepted. A client that sends neither — curl, a script — is not a page
      another site can drive, and is let through.

    Not left to FastAPI's strict content type, which covers JSON bodies only
    (stop has none) and only from the release that introduced it.
    """

    def __init__(self, app: ASGIApp, *, loopback_only: bool) -> None:
        self.app = app
        self.loopback_only = loopback_only

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        refusal = self._refusal(scope) if scope["type"] == "http" else None
        if refusal is None:
            await self.app(scope, receive, send)
            return
        response = JSONResponse({"error": "CrossSiteRefused", "detail": refusal}, 403)
        await response(scope, receive, send)

    def _refusal(self, scope: Scope) -> str | None:
        headers = Headers(scope=scope)
        host = headers.get("host", "")
        if self.loopback_only and not is_loopback(_netloc_part(host, "hostname")):
            return f"this server answers to a loopback name only, not {host!r}"
        if scope["method"] in _READS:
            return None
        site = headers.get("sec-fetch-site")
        if site is not None and site not in ("same-origin", "none"):
            return f"a {site} request cannot change anything here"
        origin = headers.get("origin")
        if origin is not None and _netloc_part(origin, "netloc") != host.lower():
            return f"a request from {origin!r} cannot change anything here"
        return None


#: The most a request body may carry. The largest thing any form or JSON
#: route here takes is a premise or a preset — kilobytes — and a scene's
#: narration is 600 characters. Starlette parses a form field of up to a
#: megabyte and FastAPI reads a JSON body whole, however large.
MAX_BODY_BYTES = 256 * 1024


class _TooLarge(HTTPException):
    """Raised from inside a body being read. An HTTPException, because FastAPI
    turns any other error while it parses a body into a 400."""

    def __init__(self) -> None:
        super().__init__(status_code=413, detail="the request body is too large")


class BodyLimit:
    """Refuse a request body over `MAX_BODY_BYTES` with 413, before any of it
    is parsed.

    Declared (`Content-Length`) or streamed, it is refused as soon as it is
    known to be too large: a 20 MB JSON body was read and parsed whole before
    its bundle path was found too long for Windows, and a megabyte of typed
    text was echoed back through the redactor.
    """

    def __init__(self, app: ASGIApp, *, limit: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = Headers(scope=scope).get("content-length")
        if declared is not None:
            try:
                size = int(declared)
            except ValueError:
                size = None
            if size is None or size > self.limit:
                await self._refuse(scope, receive, send)
                return
        received = 0
        started = False

        async def counted() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.limit:
                    raise _TooLarge()
            return message

        async def watched(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted, watched)
        except _TooLarge:
            if not started:
                await self._refuse(scope, receive, send)

    async def _refuse(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse(
            {
                "error": "TooLarge",
                "detail": f"a request body may be at most {self.limit // 1024} KB here",
            },
            status_code=413,
        )
        await response(scope, receive, send)


#: Sent with every response: no page of this server may be shown inside
#: another page's frame. The old header for browsers that predate the CSP one.
FRAME_HEADERS = (
    (b"x-frame-options", b"DENY"),
    (b"content-security-policy", b"frame-ancestors 'none'"),
)


class FrameGuard:
    """Refuse to be framed (clickjacking).

    `CrossSiteGuard` stops another site *sending* a request, but a page of
    this server loaded in a hidden frame of that site sends its own forms,
    same-origin and with this server's Origin, and passes every check: two
    clicks on a decoy placed over "Stop this run…" and "Yes, stop it" stop a
    run, and the same works for a preset's Delete. A browser refuses to put a
    response carrying these headers in a frame at all.

    Outermost — around Starlette's own error handling too (`create_app`) —
    so the guard's own 403s, auth's 401s, a crash's 500 and static files
    carry the headers too.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def framed(message: Message) -> None:
            if message["type"] == "http.response.start":
                names = {k.lower() for k, _ in message.get("headers") or []}
                message["headers"] = [
                    *(message.get("headers") or []),
                    *(h for h in FRAME_HEADERS if h[0] not in names),
                ]
            await send(message)

        await self.app(scope, receive, framed)


def _is_api(path: str) -> bool:
    """Whether `path` is the JSON API's (`/api/...`), not a screen's."""
    return path == "/api" or path.startswith("/api/")


def _netloc_part(value: str, part: str) -> str:
    """`hostname` of a Host header or `netloc` of an Origin, lowercased; ""
    for one too malformed to parse."""
    try:
        parsed = urlsplit(value if part == "netloc" else f"//{value}")
        return (getattr(parsed, part) or "").lower()
    except ValueError:
        return ""


def make_templates(redactor: Redactor | None = None) -> Jinja2Templates:
    """Jinja2 with autoescape on for every template, not only `*.html`.

    Everything these pages render is story text or a path — a model wrote the
    first, and either can hold `<`, `&` or a quote. Starlette's default escapes
    by file extension; this does not depend on a partial being named right.

    With a `redactor`, every value a template prints goes through it (PRD
    12.6, "secrets are never rendered"): the screens show text read from
    bundle files — a premise, a transcript, a report — and a key pasted into
    a premise reaches all of them. One choke point, not one per template.
    """
    from markupsafe import Markup

    from mnp_web import views

    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(TEMPLATES_DIR),
        autoescape=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    if redactor is not None:

        def redact(value: object) -> object:
            # Markup is already escaped; the marker holds nothing to escape,
            # so it stays Markup rather than being escaped a second time.
            if isinstance(value, Markup):
                return Markup(redactor.redact(str(value)))
            if isinstance(value, str):
                return redactor.redact(value)
            return value

        env.finalize = redact
    env.filters.update(views.FILTERS)
    env.globals.update(views.GLOBALS)
    return Jinja2Templates(env=env)


def create_app(
    settings: WebSettings | None = None,
    *,
    program: Sequence[str] | None = None,
    produce_program: Sequence[str] | None = None,
    poll_s: float = 0.5,
    stop_grace_s: float = 5.0,
    sse_ping_s: float = 15.0,
    library_prefix: str = "",
) -> FastAPI:
    """Build the app. Refuses to exist under settings PRD 3.5 rejects.

    `program` is the argv prefix that runs mnp-story — the installed console
    script by default, a stub in tests. Building the app touches nothing on
    disk; the supervisor takes the workspace when the app starts (lifespan,
    or `mnp-web serve` before it binds) and lets go when it stops, without
    stopping any run.
    """
    settings = settings or load_settings()
    settings.check()

    # Built once, after `load_env`, so a key that lives only in `.env` is one
    # it knows to strip from everything a child says.
    redactor = Redactor.from_env()
    cwd = Path.cwd()
    supervisor = Supervisor(
        settings,
        program=program,
        cwd=cwd,
        redactor=redactor,
        poll_s=poll_s,
        stop_grace_s=stop_grace_s,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        supervisor.start()
        try:
            yield
        finally:
            supervisor.shutdown()

    # No generated API docs: this is a UI for one operator, and every extra
    # route is surface on a process that can spend money.
    app = FastAPI(
        title="mnp-web",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.templates = make_templates(redactor)
    app.state.redactor = redactor
    app.state.story_cli = StoryCLI(program, cwd=cwd, redactor=redactor, env=settings.child_env)
    # `produce_program` is mnp-produce's prefix, likewise: installed by default.
    app.state.produce_cli = ProduceCLI(
        produce_program, cwd=cwd, redactor=redactor, env=settings.child_env
    )
    app.state.supervisor = supervisor
    # The workspace is skipped even when it sits under the stories root: it
    # holds run logs, not stories.
    app.state.library = Library(
        settings.stories_root, skip=[settings.workspace], redactor=redactor
    )
    # Reviews awaiting confirmation, each behind a one-time token (PRD 12.6).
    app.state.reviews = Reviews()
    app.state.poll_s = poll_s
    app.state.sse_ping_s = sse_ping_s
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    from mnp_web.routes import (
        archive,
        edit,
        library,
        new,
        outputs,
        presets,
        produce,
        rework,
        run_screens,
        runs,
        stories,
        story,
    )
    from mnp_web.routes import settings as settings_screen

    app.state.library_url = library_prefix + "/"
    app.state.templates.env.globals["library_url"] = app.state.library_url
    app.include_router(library.router, prefix=library_prefix)
    app.include_router(outputs.router)
    app.include_router(produce.router)
    app.include_router(settings_screen.router)
    # Before the Story screen: its `/story/{path}` takes any path, and would
    # read `/story/x/edit` as a story named `x/edit`.
    app.include_router(edit.router)
    # Likewise `/story/x/regenerate` and `/story/x/audit`, and
    # `/story/x/archive` and `/story/x/delete`.
    app.include_router(rework.router)
    app.include_router(archive.router)
    app.include_router(story.router)
    app.include_router(new.router)
    app.include_router(run_screens.router)
    app.include_router(presets.router)
    app.include_router(runs.router)
    app.include_router(stories.router)

    @app.exception_handler(RequestError)
    async def refused(_: Request, exc: RequestError) -> JSONResponse:
        return JSONResponse(redactor.redact_obj(exc.as_dict()), status_code=exc.status)

    @app.exception_handler(StoryCLIError)
    async def cli_failed(_: Request, exc: StoryCLIError) -> JSONResponse:
        return JSONResponse(redactor.redact_obj(exc.as_dict()), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def malformed(request: Request, exc: RequestValidationError) -> Response:
        """A request FastAPI could not parse, as this module answers every
        refusal — and without the input. FastAPI's own answer quotes each bad
        value back (`"input": ...`): a key pasted into the wrong field, or a
        ceiling field, came straight back in the response (PRD 12.6).

        JSON for the API (`/api/...`); a page for a screen, where a browser
        given `/story/x?part=0` showed the operator raw JSON."""
        problems = [
            f"{'.'.join(str(p) for p in e.get('loc', ())) or 'request'}: {e.get('msg', '')}"
            for e in exc.errors()
        ]
        if not _is_api(request.url.path):
            return app.state.templates.TemplateResponse(
                request,
                "message.html",
                {
                    "title": "This address could not be read",
                    "lines": [
                        "Part of the address this page was asked for is not a value it "
                        "takes, so nothing was shown and nothing was changed:",
                        *(problems[:5] or ["the request could not be read"]),
                    ],
                    "links": [(app.state.library_url, "Back to the Library")],
                },
                status_code=422,
            )
        body = {
            "error": "InvalidRequest",
            "detail": "; ".join(problems[:5]) or "the request could not be read",
            "problems": problems,
        }
        return JSONResponse(redactor.redact_obj(body), status_code=422)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    # Innermost: every refusal below — cross-site, auth — answers first, and
    # nothing reaches a route's parser past the limit.
    app.add_middleware(BodyLimit)
    if settings.auth_enabled:
        assert settings.auth_password is not None
        app.add_middleware(
            BasicAuth,
            username=settings.auth_username,
            password=settings.auth_password.get_secret_value(),
        )
    # Outside auth, so a cross-site request is refused before auth answers it:
    # a 401 would have the browser prompt for this server's password on a
    # page that is not this server's. Beyond loopback, auth is mandatory and
    # a rebound hostname carries none of this origin's credentials.
    app.add_middleware(CrossSiteGuard, loopback_only=is_loopback(settings.host))
    # Outside even that, so every answer — the guard's refusals included —
    # tells the browser never to frame it. Wrapped around the whole stack, not
    # added as middleware: Starlette puts its ServerErrorMiddleware outside
    # every user middleware, so an unhandled exception's 500 went out with
    # neither header.
    build_stack = app.build_middleware_stack
    app.build_middleware_stack = lambda: FrameGuard(build_stack())  # type: ignore[method-assign]
    return app
