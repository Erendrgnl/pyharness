"""Tipli event dağıtımı.

Beş mod vardır:

- emit      : dinleyiciler sırayla gözlemler, dönüş değeri yok, hatalar izole edilir
- parallel  : bütün dinleyiciler aynı anda çalışır ve beklenir
- serial    : sırayla çalışır, ilk ``None`` olmayan değer döner
- bail      : ``serial`` ile aynı ama senkron fonksiyonlar için de uygundur
- waterfall : middleware zinciri; dinleyici ``(*args, next)`` alır, ``await next()``
              çağırarak devreder ya da çağırmadan kısa devre yapar
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger("harness.events")

Listener = Callable[..., Any]


async def maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class Events:
    def __init__(self) -> None:
        self._listeners: dict[str, list[Listener]] = defaultdict(list)

    def add(self, name: str, listener: Listener, prepend: bool = False) -> Callable[[], None]:
        bucket = self._listeners[name]
        if prepend:
            bucket.insert(0, listener)
        else:
            bucket.append(listener)

        def off() -> None:
            try:
                bucket.remove(listener)
            except ValueError:
                pass

        return off

    def listeners(self, name: str) -> list[Listener]:
        return list(self._listeners.get(name, ()))

    async def emit(self, name: str, *args: Any) -> None:
        for fn in self.listeners(name):
            try:
                await maybe_await(fn(*args))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("'%s' dinleyicisi hata verdi", name)

    async def parallel(self, name: str, *args: Any) -> None:
        fns = self.listeners(name)
        if not fns:
            return
        results = await asyncio.gather(*(maybe_await(fn(*args)) for fn in fns), return_exceptions=True)
        for r in results:
            if isinstance(r, BaseException) and not isinstance(r, asyncio.CancelledError):
                log.error("'%s' paralel dinleyicisi hata verdi: %r", name, r)

    async def serial(self, name: str, *args: Any) -> Any:
        for fn in self.listeners(name):
            result = await maybe_await(fn(*args))
            if result is not None:
                return result
        return None

    bail = serial

    async def waterfall(self, name: str, *args: Any, final: Callable[..., Awaitable[Any] | Any]) -> Any:
        chain = self.listeners(name)

        async def call(i: int) -> Any:
            if i >= len(chain):
                return await maybe_await(final(*args))
            return await maybe_await(chain[i](*args, lambda: call(i + 1)))

        return await call(0)
