"""Uma versão só: pacote Python, painel e a página Novidades (web/src/releases.json)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]


def test_versoes_iguais():
    from hub import __version__

    pyproject = tomllib.loads((RAIZ / "backend" / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    web = json.loads((RAIZ / "web" / "package.json").read_text(encoding="utf-8"))["version"]
    releases = json.loads((RAIZ / "web" / "src" / "releases.json").read_text(encoding="utf-8"))
    assert __version__ == pyproject == web
    # A nota mais recente cobre a versão atual: a mesma (versao) ou um intervalo (versao até ate).
    nota = releases[0]
    v = tuple(int(x) for x in __version__.split("."))
    de = tuple(int(x) for x in nota["versao"].split("."))
    ate = tuple(int(x) for x in nota.get("ate", nota["versao"]).split("."))
    assert de <= v <= ate, (__version__, nota["versao"], nota.get("ate"))


def test_releases_nos_tres_idiomas():
    releases = json.loads((RAIZ / "web" / "src" / "releases.json").read_text(encoding="utf-8"))
    for r in releases:
        assert set(r["titulo"]) == set(r["itens"]) == {"pt", "en", "es"}, r["versao"]
        assert len({len(v) for v in r["itens"].values()}) == 1, r["versao"]  # mesma lista nos três
