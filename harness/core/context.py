"""Eklenti çalışma zamanı: servisler, inject çözümlemesi ve geri alınabilir etkiler.

Kurallar
--------
1. Bir eklenti, ``inject`` içindeki zorunlu servislerin hepsi kayıtlı olduğunda başlar.
2. Bir servis kaydedildiğinde onu bekleyen eklentiler yeniden değerlendirilir
   (zincirleme başlatma).
3. Bir servis kaldırılmadan *önce* ona bağlı çalışan eklentiler durdurulur ve
   tekrar bekleme durumuna alınır.
4. Her kayıt bir disposer bırakır; eklenti durunca disposer'lar ters sırada çalışır.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from .events import Events, maybe_await

log = logging.getLogger("harness.core")

Disposer = Callable[[], Awaitable[None] | None]


class State(str, Enum):
    WAITING = "waiting"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    FAILED = "failed"
    DISABLED = "disabled"


class _TaskLock:
    """Aynı görev içinde yeniden girilebilen asyncio kilidi."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._owner: asyncio.Task | None = None
        self._depth = 0

    @contextlib.asynccontextmanager
    async def hold(self):
        me = asyncio.current_task()
        if self._owner is me:
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
            return
        await self._lock.acquire()
        self._owner, self._depth = me, 1
        try:
            yield
        finally:
            self._owner, self._depth = None, 0
            self._lock.release()


def _parse_inject(spec: Any) -> tuple[frozenset[str], frozenset[str]]:
    if not spec:
        return frozenset(), frozenset()
    if isinstance(spec, dict):
        return frozenset(spec.get("required", ())), frozenset(spec.get("optional", ()))
    return frozenset(spec), frozenset()


@dataclass(eq=False)
class PluginRuntime:
    id: str
    module_name: str
    module: Any
    config: Any
    required: frozenset[str] = frozenset()
    optional: frozenset[str] = frozenset()
    state: State = State.WAITING
    missing: set[str] = field(default_factory=set)
    error: str | None = None
    disposers: list[Disposer] = field(default_factory=list)
    provided: set[str] = field(default_factory=set)
    protected: bool = False

    @property
    def name(self) -> str:
        return getattr(self.module, "name", self.id)

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "module": self.module_name,
            "name": self.name,
            "description": (getattr(self.module, "__doc__", None) or "").strip().split("\n")[0],
            "state": self.state.value,
            "missing": sorted(self.missing),
            "error": self.error,
            "provides": sorted(self.provided),
            "inject": sorted(self.required),
            "protected": self.protected,
        }


class Root:
    """Bütün eklenti ağacının sahibi."""

    def __init__(self, settings: Any = None, data_dir: Path | None = None) -> None:
        self.settings = settings
        self.data_dir = data_dir
        self.events = Events()
        self.services: dict[str, Any] = {}
        self.owner: dict[str, PluginRuntime | None] = {}
        self.dependents: dict[str, set[PluginRuntime]] = defaultdict(set)
        self.plugins: dict[str, PluginRuntime] = {}
        self.lock = _TaskLock()
        self.root_disposers: list[Disposer] = []
        self.ctx = Context(self, None)

    # ---------------------------------------------------------------- mount
    async def mount(self, runtime: PluginRuntime) -> None:
        async with self.lock.hold():
            if runtime.id in self.plugins:
                raise RuntimeError(f"eklenti id çakışması: {runtime.id}")
            self.plugins[runtime.id] = runtime
            req, opt = _parse_inject(getattr(runtime.module, "inject", ()))
            runtime.required, runtime.optional = req, opt
            await self._try_start(runtime)

    async def unmount(self, plugin_id: str) -> None:
        async with self.lock.hold():
            runtime = self.plugins.pop(plugin_id, None)
            if runtime is None:
                return
            await self._stop(runtime)
            runtime.state = State.DISABLED

    async def retry(self, plugin_id: str) -> None:
        async with self.lock.hold():
            runtime = self.plugins.get(plugin_id)
            if runtime and runtime.state in (State.FAILED, State.WAITING):
                runtime.error = None
                await self._try_start(runtime)

    async def _try_start(self, runtime: PluginRuntime) -> None:
        runtime.missing = set(runtime.required) - self.services.keys()
        if runtime.missing:
            runtime.state = State.WAITING
            return
        await self._start(runtime)

    async def _start(self, runtime: PluginRuntime) -> None:
        runtime.state = State.STARTING
        runtime.error = None
        for key in runtime.required:
            self.dependents[key].add(runtime)
        ctx = Context(self, runtime)
        apply = getattr(runtime.module, "apply", None)
        try:
            if apply is None:
                raise RuntimeError("modülde apply(ctx, config) yok")
            await maybe_await(apply(ctx, runtime.config))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # başlatma hatası: yarım kalan kayıtları geri al
            log.exception("eklenti başlatılamadı: %s", runtime.id)
            await self._stop(runtime)
            runtime.state = State.FAILED
            runtime.error = f"{type(exc).__name__}: {exc}"
            return
        runtime.state = State.RUNNING
        log.info("eklenti çalışıyor: %s", runtime.id)

    async def _stop(self, runtime: PluginRuntime) -> None:
        if runtime.state not in (State.RUNNING, State.STARTING):
            return
        runtime.state = State.STOPPING
        while runtime.disposers:
            dispose = runtime.disposers.pop()
            try:
                await maybe_await(dispose())
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("disposer hatası (%s)", runtime.id)
        for key in runtime.required:
            self.dependents[key].discard(runtime)
        runtime.state = State.WAITING
        log.info("eklenti durdu: %s", runtime.id)

    # ------------------------------------------------------------- services
    async def register_service(self, key: str, service: Any, owner: PluginRuntime | None) -> None:
        async with self.lock.hold():
            if key in self.services:
                prev = self.owner.get(key)
                raise RuntimeError(f"'{key}' servisi zaten {prev.id if prev else 'root'} tarafından sağlanıyor")
            self.services[key] = service
            self.owner[key] = owner
            if owner is not None:
                owner.provided.add(key)
            ready = [rt for rt in self.plugins.values() if rt.state == State.WAITING and key in rt.missing]
            for rt in ready:
                rt.missing.discard(key)
            for rt in ready:
                if not rt.missing and rt.state == State.WAITING:
                    await self._start(rt)
            await self.events.emit("service/added", key)

    async def unregister_service(self, key: str) -> None:
        async with self.lock.hold():
            if key not in self.services:
                return
            for rt in list(self.dependents.get(key, ())):
                await self._stop(rt)
                rt.missing = {key} | (set(rt.required) - self.services.keys())
                rt.state = State.WAITING
            owner = self.owner.pop(key, None)
            if owner is not None:
                owner.provided.discard(key)
            self.services.pop(key, None)
            await self.events.emit("service/removed", key)

    def pending_report(self) -> list[dict[str, Any]]:
        """Açılış sonunda hâlâ bekleyen eklentiler ve olası döngüler."""
        report = []
        for rt in self.plugins.values():
            if rt.state == State.WAITING:
                report.append({"id": rt.id, "missing": sorted(rt.missing)})
        return report

    async def dispose(self) -> None:
        async with self.lock.hold():
            for pid in reversed(list(self.plugins)):
                await self._stop(self.plugins[pid])
            while self.root_disposers:
                with contextlib.suppress(Exception):
                    await maybe_await(self.root_disposers.pop()())


class Context:
    """Eklentilere verilen bağlam. Servisler ``ctx.get('x')`` ya da ``ctx.x`` ile okunur."""

    def __init__(self, root: Root, plugin: PluginRuntime | None) -> None:
        self._root = root
        self._plugin = plugin

    # --- erişim -----------------------------------------------------------
    @property
    def root(self) -> Root:
        return self._root

    @property
    def plugin(self) -> PluginRuntime | None:
        return self._plugin

    @property
    def settings(self) -> Any:
        return self._root.settings

    @property
    def data_dir(self) -> Path:
        assert self._root.data_dir is not None
        return self._root.data_dir

    @property
    def events(self) -> Events:
        return self._root.events

    def get(self, key: str, default: Any = None) -> Any:
        return self._root.services.get(key, default)

    def __getattr__(self, key: str) -> Any:
        if key.startswith("_"):
            raise AttributeError(key)
        try:
            return self._root.services[key]
        except KeyError:
            raise AttributeError(f"servis kayıtlı değil: {key}") from None

    # --- geri alınabilir etkiler -----------------------------------------
    def effect(self, disposer: Disposer) -> Disposer:
        if self._plugin is None:
            self._root.root_disposers.append(disposer)
        else:
            self._plugin.disposers.append(disposer)
        return disposer

    async def provide(self, key: str, service: Any) -> None:
        await self._root.register_service(key, service, self._plugin)
        self.effect(lambda: self._root.unregister_service(key))

    def on(self, name: str, listener: Callable[..., Any], *, prepend: bool = False) -> Disposer:
        off = self._root.events.add(name, listener, prepend)
        return self.effect(off)

    def spawn(self, coro: Coroutine[Any, Any, Any], *, name: str | None = None) -> asyncio.Task:
        """Eklentiye bağlı arka plan görevi; eklenti durunca iptal edilir."""
        task = asyncio.create_task(coro, name=name)

        async def cancel() -> None:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

        def _report(t: asyncio.Task) -> None:
            if not t.cancelled() and t.exception():
                log.error("arka plan görevi çöktü (%s): %r", name, t.exception())

        task.add_done_callback(_report)
        self.effect(cancel)
        return task

    # --- event kısayolları ----------------------------------------------
    async def emit(self, name: str, *args: Any) -> None:
        await self._root.events.emit(name, *args)

    async def parallel(self, name: str, *args: Any) -> None:
        await self._root.events.parallel(name, *args)

    async def serial(self, name: str, *args: Any) -> Any:
        return await self._root.events.serial(name, *args)

    async def waterfall(self, name: str, *args: Any, final: Callable[..., Any]) -> Any:
        return await self._root.events.waterfall(name, *args, final=final)
