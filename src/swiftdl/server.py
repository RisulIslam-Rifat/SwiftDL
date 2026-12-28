"""Local HTTP API on 127.0.0.1.

The browser-extension native messaging host (and the second-instance
launcher) talk to the running SwiftDL through this API.  It is bound to
localhost only and requires the shared token from settings.json.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from aiohttp import web

from . import __version__
from .engine import AddSpec, DownloadEngine
from .utils import classify_url

log = logging.getLogger("swiftdl.server")


class ApiServer:
    def __init__(
        self,
        engine: DownloadEngine,
        token: str,
        on_focus: Callable[[], None] | None = None,
        torrent: Any = None,
        video: Any = None,
    ):
        self.engine = engine
        self.token = token
        self.on_focus = on_focus
        self.torrent = torrent      # TorrentManager | None
        self.video = video          # VideoManager | None
        self.runner: web.AppRunner | None = None
        self.port: int | None = None

    # -- auth -------------------------------------------------------------
    def _authorized(self, request: web.Request) -> bool:
        got = request.headers.get("X-SwiftDL-Token") or request.query.get("token", "")
        return bool(got) and got == self.token

    # -- routes -----------------------------------------------------------
    async def _ping(self, request: web.Request) -> web.Response:
        # unauthenticated on purpose: used to detect a running instance
        return web.json_response(
            {"ok": True, "app": "SwiftDL", "version": __version__}
        )

    async def _status(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=403)
        jobs = self.engine.snapshot()
        counts: dict[str, int] = {}
        for j in jobs:
            counts[j["status"]] = counts.get(j["status"], 0) + 1
        return web.json_response(
            {
                "ok": True,
                "jobs": len(jobs),
                "counts": counts,
                "speed": self.engine.total_speed(),
            }
        )

    async def _jobs(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=403)
        return web.json_response({"ok": True, "jobs": self.engine.snapshot()})

    async def _add(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=403)
        try:
            payload: dict[str, Any] = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "invalid JSON"}, status=400
            )
        url = (payload.get("url") or "").strip()
        if not url:
            return web.json_response({"ok": False, "error": "url required"}, status=400)

        # route to the right subsystem: torrent / video / plain HTTP
        kind = str(payload.get("kind") or "") or classify_url(url)
        save_dir = str(payload.get("dir") or "")
        if kind == "torrent":
            if not self.torrent:
                return web.json_response(
                    {"ok": False, "error": "BitTorrent support unavailable"},
                    status=400,
                )
            try:
                jid = await asyncio.to_thread(
                    self.torrent.add, url, save_dir,
                    bool(payload.get("seed")), False,
                )
            except Exception as e:  # noqa: BLE001
                return web.json_response({"ok": False, "error": str(e)}, status=400)
            return web.json_response({"ok": True, "id": jid, "kind": "torrent"})
        if kind == "video":
            if not self.video:
                return web.json_response(
                    {"ok": False, "error": "video support unavailable"},
                    status=400,
                )
            try:
                jid = await asyncio.to_thread(
                    self.video.add, url, str(payload.get("format") or "best"),
                    save_dir,
                )
            except Exception as e:  # noqa: BLE001
                return web.json_response({"ok": False, "error": str(e)}, status=400)
            return web.json_response({"ok": True, "id": jid, "kind": "video"})

        headers: dict[str, str] = {}
        cookies = payload.get("cookies")
        if cookies:
            headers["Cookie"] = str(cookies)
        extra = payload.get("headers")
        if isinstance(extra, dict):
            headers.update({str(k): str(v) for k, v in extra.items()})

        spec = AddSpec(
            url=url,
            filename=str(payload.get("filename") or ""),
            save_dir=str(payload.get("dir") or ""),
            referer=str(payload.get("referrer") or payload.get("referer") or ""),
            headers=headers,
            conns=int(payload.get("conns") or 0),
        )
        try:
            jid = await self.engine.add_async(spec)
        except Exception as e:  # noqa: BLE001 - report to the caller
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        return web.json_response({"ok": True, "id": jid})

    async def _media(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=403)
        jobs: list[dict[str, Any]] = []
        if self.torrent:
            jobs.extend(self.torrent.snapshot())
        if self.video:
            jobs.extend(self.video.snapshot())
        jobs.sort(key=lambda j: j.get("created") or 0)
        return web.json_response({"ok": True, "jobs": jobs})

    async def _probe(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=403)
        if not self.video:
            return web.json_response(
                {"ok": False, "error": "video support unavailable"}, status=400
            )
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        url = str(payload.get("url") or "").strip()
        if not url:
            return web.json_response({"ok": False, "error": "url required"}, status=400)
        try:
            info = await asyncio.to_thread(self.video.probe, url)
        except Exception as e:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        return web.json_response({"ok": True, **info})

    async def _command(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"ok": False, "error": "bad token"}, status=403)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        action = payload.get("action", "")
        jid = payload.get("id")
        mkind = payload.get("kind", "")  # 'torrent' | 'video' | '' (HTTP job)
        try:
            if mkind in ("torrent", "video") and jid is not None:
                mgr = self.torrent if mkind == "torrent" else self.video
                if mgr is None:
                    return web.json_response(
                        {"ok": False, "error": f"{mkind} support unavailable"},
                        status=400,
                    )
                mid = int(jid)
                if action == "pause":
                    await asyncio.to_thread(mgr.pause, mid)
                elif action == "resume":
                    await asyncio.to_thread(mgr.resume, mid)
                elif action == "cancel":
                    await asyncio.to_thread(mgr.cancel, mid)
                elif action == "remove":
                    await asyncio.to_thread(
                        mgr.remove, mid, bool(payload.get("delete_file"))
                    )
                else:
                    return web.json_response(
                        {"ok": False, "error": f"unknown action: {action}"}, status=400
                    )
                return web.json_response({"ok": True})
            if action == "focus":
                if self.on_focus:
                    self.on_focus()
            elif action == "pause" and jid is not None:
                await self.engine.pause_async(int(jid))
            elif action == "resume" and jid is not None:
                await self.engine.resume_async(int(jid))
            elif action == "cancel" and jid is not None:
                await self.engine.cancel_async(int(jid))
            elif action == "pause_all":
                await self.engine.pause_all_async()
            elif action == "resume_all":
                await self.engine.resume_all_async()
            elif action == "remove" and jid is not None:
                delete_file = bool(payload.get("delete_file"))
                await self.engine._remove(int(jid), delete_file)
            else:
                return web.json_response(
                    {"ok": False, "error": f"unknown action: {action}"}, status=400
                )
        except Exception as e:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        return web.json_response({"ok": True})

    # -- lifecycle --------------------------------------------------------
    async def start(self, preferred_port: int) -> int:
        """Bind, walking up to +10 ports if the preferred one is taken.

        Returns the port actually used.  Raises OSError if none are free.
        """
        app = web.Application()
        app.router.add_get("/api/ping", self._ping)
        app.router.add_get("/api/status", self._status)
        app.router.add_get("/api/jobs", self._jobs)
        app.router.add_post("/api/add", self._add)
        app.router.add_get("/api/media", self._media)
        app.router.add_post("/api/media/probe", self._probe)
        app.router.add_post("/api/command", self._command)

        last_err: OSError | None = None
        for port in range(preferred_port, preferred_port + 10):
            try:
                self.runner = web.AppRunner(app, access_log=None)
                await self.runner.setup()
                site = web.TCPSite(self.runner, "127.0.0.1", port)
                await site.start()
                self.port = port
                log.info("API listening on 127.0.0.1:%d", port)
                return port
            except OSError as e:
                last_err = e
                self.runner = None
                continue
        raise last_err or OSError("no free port")

    async def stop(self) -> None:
        if self.runner:
            await self.runner.cleanup()
            self.runner = None
