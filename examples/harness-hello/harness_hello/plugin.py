"""Örnek eklenti: hello_world aracı ve bir sistem prompt bölümü.

Bir eklenti üç şey tanımlar:
    inject : başlamadan önce hazır olması gereken servisler
    Config : (isteğe bağlı) bundle/profil config'ini doğrulayan Pydantic modeli
    apply  : kayıtları yapan fonksiyon; her kayıt ctx.effect ile geri alınabilir
"""
from __future__ import annotations

from pydantic import BaseModel, Field

from harness.plugins.tools import ToolExecution, add_tool, tool

name = "hello"
inject = ("tools", "system_prompt")


class Config(BaseModel):
    greeting: str = "Merhaba"


class HelloArgs(BaseModel):
    name: str = Field(description="Selamlanacak kişi")


async def apply(ctx, config: Config) -> None:
    @tool(description="Birini selamlar.", read_only=True)
    async def hello_world(ex: ToolExecution, args: HelloArgs) -> str:
        return f"{config.greeting}, {args.name}! (kullanıcı #{ex.user_id})"

    add_tool(ctx, hello_world)
    ctx.effect(ctx.system_prompt.section(
        "hello", lambda agent: "Kullanıcı selamlanmak isterse hello_world aracını kullan.", order=50))
