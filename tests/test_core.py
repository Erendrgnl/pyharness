"""Çekirdek: inject çözümlemesi, zincirleme başlatma, kademeli durdurma, waterfall."""
from __future__ import annotations

import types

from harness.core.context import PluginRuntime, Root, State
from harness.core.events import Events


def make(pid: str, inject=(), provides: str | None = None, log: list | None = None, fail: bool = False):
    mod = types.ModuleType(pid)
    mod.inject = inject

    async def apply(ctx, config):
        if fail:
            raise RuntimeError("bilerek")
        if log is not None:
            log.append(f"start:{pid}")
            ctx.effect(lambda: log.append(f"stop:{pid}"))
        if provides:
            await ctx.provide(provides, object())

    mod.apply = apply
    return PluginRuntime(id=pid, module_name=pid, module=mod, config={})


async def test_inject_chain_and_cascade():
    root = Root()
    log: list[str] = []
    c = make("c", inject=("b",), log=log)
    b = make("b", inject=("a",), provides="b", log=log)
    a = make("a", provides="a", log=log)
    await root.mount(c)
    await root.mount(b)
    assert c.state == b.state == State.WAITING
    assert c.missing == {"b"} and b.missing == {"a"}
    await root.mount(a)  # zincirleme: a → b → c
    assert [x.state for x in (a, b, c)] == [State.RUNNING] * 3
    assert log == ["start:a", "start:b", "start:c"]

    log.clear()
    await root.unmount("a")  # kademeli durdurma, ters sırada
    assert log == ["stop:c", "stop:b", "stop:a"]
    assert b.state == c.state == State.WAITING
    assert "a" in b.missing and "b" not in root.services

    log.clear()
    await root.mount(make("a", provides="a", log=log))  # servis geri gelince otomatik başlar
    assert b.state == c.state == State.RUNNING


async def test_failed_plugin_rolls_back():
    root = Root()
    bad = make("bad", fail=True)
    await root.mount(bad)
    assert bad.state == State.FAILED and "bilerek" in bad.error


async def test_waterfall_short_circuit_and_order():
    ev = Events()
    seen = []

    async def first(x, nxt):
        seen.append("first")
        return (await nxt()) + 1

    async def deny(x, nxt):
        seen.append("deny")
        return 100

    ev.add("w", first)
    assert await ev.waterfall("w", 1, final=lambda x: x) == 2
    ev.add("w", deny)
    assert await ev.waterfall("w", 1, final=lambda x: x) == 101
    assert seen == ["first", "first", "deny"]
