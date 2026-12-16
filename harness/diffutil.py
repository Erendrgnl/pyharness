"""Onay kartları için "önce → sonra" özeti (ajanın bir kaydı düzenlemesi istendiğinde)."""
from __future__ import annotations

import difflib
from typing import Any


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    if isinstance(v, bool):
        return "evet" if v else "hayır"
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v) or "(boş)"
    return str(v)


def changes(old: dict[str, Any], new: dict[str, Any], labels: dict[str, str] | None = None) -> dict[str, str]:
    """Değişen alanları onay kartı ``detail`` sözlüğü olarak döndürür; değişiklik yoksa boş sözlük.

    Çok satırlı metinler birleşik fark (unified diff) olarak, diğer değerler ``önce → sonra`` olarak verilir.
    """
    out: dict[str, str] = {}
    for key, nv in new.items():
        ov = old.get(key)
        if ov == nv:
            continue
        label = (labels or {}).get(key, key)
        if isinstance(ov, str) and isinstance(nv, str) and "\n" in ov + nv:
            diff = difflib.unified_diff(ov.splitlines(), nv.splitlines(), "önce", "sonra", lineterm="", n=2)
            out[f"{label} (fark)"] = "\n".join(diff)
        else:
            out[label] = f"{_fmt(ov)}  →  {_fmt(nv)}"
    return out
