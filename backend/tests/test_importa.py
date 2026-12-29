"""Todo módulo do worker importa (pega erro de sintaxe ou import quebrado antes do deploy)."""

from __future__ import annotations

import importlib
import pkgutil

import hub


def test_todos_os_modulos_importam():
    nomes = [m.name for m in pkgutil.walk_packages(hub.__path__, "hub.")]
    assert len(nomes) > 20
    for nome in nomes:
        importlib.import_module(nome)
