"""Kullanıcı çalışma dizinleri ve güvenli yol çözümleme (ctx.workspace)."""
from __future__ import annotations

from pathlib import Path

name = "workspace"
inject = ()


class WorkspaceError(Exception):
    pass


class Workspaces:
    def __init__(self, root: Path, per_user: bool) -> None:
        self.root = root
        self.per_user = per_user
        self.root.mkdir(parents=True, exist_ok=True)

    def for_user(self, user_id: int) -> Path:
        path = self.root / f"u{user_id}" if self.per_user else self.root
        path.mkdir(parents=True, exist_ok=True)
        return path.resolve()

    @staticmethod
    def resolve(base: Path, relative: str) -> Path:
        """Yolu çalışma dizini içinde çözer; dışarı çıkan yolları reddeder."""
        base = base.resolve()
        candidate = (base / relative).resolve() if not Path(relative).is_absolute() else Path(relative).resolve()
        if candidate != base and base not in candidate.parents:
            raise WorkspaceError(f"yol çalışma dizini dışında: {relative}")
        return candidate


async def apply(ctx, config) -> None:
    ws = ctx.settings.workspace
    root = Path(ws.root) if ws.root else ctx.data_dir / "workspaces"
    await ctx.provide("workspace", Workspaces(root, ws.per_user))
