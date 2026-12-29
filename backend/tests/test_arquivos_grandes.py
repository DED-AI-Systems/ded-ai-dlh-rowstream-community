"""Arquivos grandes em lotes: JSON (lista, JSON Lines, objeto) e Excel sem carregar tudo."""

from __future__ import annotations

import json

import pytest

from hub.connectors.base import ConnectorError
from hub.connectors.sources import files
from hub.connectors.sources.files import FileSource


def _ler(path, monkeypatch, lote=3, fmt="json"):
    monkeypatch.setenv("HUB_PASTA_ARQUIVOS", str(path.parent))
    monkeypatch.setattr(files, "LOTE", lote)
    src = FileSource({"url": str(path), "format": fmt})
    return [t for _, t in src._tables(path, str(path))]


def test_json_lista_em_lotes(tmp_path, monkeypatch):
    # > 1 MB: itens e números atravessam o limite entre os blocos lidos.
    regs = [{"id": i, "valor": 1234567.25 + i, "nome": "x" * 50} for i in range(15_000)]
    p = tmp_path / "dados.json"
    p.write_text(json.dumps(regs, indent=1), encoding="utf-8")
    assert p.stat().st_size > 1 << 20
    tabelas = _ler(p, monkeypatch, lote=4000)
    assert [t.num_rows for t in tabelas] == [4000, 4000, 4000, 3000]
    ids = [i for t in tabelas for i in t.column("id").to_pylist()]
    assert ids == list(range(15_000))
    assert tabelas[-1].column("valor").to_pylist()[-1] == 1234567.25 + 14_999


def test_json_lines_e_objeto_com_lista(tmp_path, monkeypatch):
    p = tmp_path / "linhas.json"
    p.write_text("\n".join(json.dumps({"a": i}) for i in range(7)) + "\n", encoding="utf-8")
    assert sum(t.num_rows for t in _ler(p, monkeypatch)) == 7

    p = tmp_path / "um.json"
    p.write_text(json.dumps({"data": [{"a": 1}, {"a": 2}]}), encoding="utf-8")
    assert [t.column("a").to_pylist() for t in _ler(p, monkeypatch)] == [[1, 2]]

    p = tmp_path / "formatado.json"
    p.write_text(json.dumps({"itens": [{"a": i} for i in range(5)]}, indent=2), encoding="utf-8")
    assert sum(t.num_rows for t in _ler(p, monkeypatch)) == 5

    p = tmp_path / "escalares.json"
    p.write_text("[1, 2, 3]", encoding="utf-8")
    assert _ler(p, monkeypatch)[0].column("valor").to_pylist() == [1, 2, 3]


def test_json_invalido_ou_grande_demais(tmp_path, monkeypatch):
    p = tmp_path / "quebrado.json"
    p.write_text('[{"a": 1}, {"a": ', encoding="utf-8")
    with pytest.raises(ConnectorError, match="JSON"):
        _ler(p, monkeypatch)

    p = tmp_path / "objeto.json"
    p.write_text(json.dumps({"itens": [{"a": i} for i in range(50)]}, indent=2), encoding="utf-8")
    monkeypatch.setattr(files, "JSON_OBJETO_MAX_MB", 0.0001)
    with pytest.raises(ConnectorError, match="JSON Lines"):
        _ler(p, monkeypatch)


def test_excel_em_lotes(tmp_path, monkeypatch):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Vendas"
    ws.append(["id", "produto"])
    for i in range(10):
        ws.append([i, f"p{i}"])
    p = tmp_path / "planilha.xlsx"
    wb.save(p)
    tabelas = _ler(p, monkeypatch, lote=4, fmt="excel")
    assert [t.num_rows for t in tabelas] == [4, 4, 2]
    assert [i for t in tabelas for i in t.column("id").to_pylist()] == list(range(10))


def test_pasta_nenhuma_desliga_caminho_local(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_PASTA_ARQUIVOS", "nenhuma")
    with pytest.raises(ConnectorError, match="Caminho local"):
        FileSource({"url": str(tmp_path / "x.csv")}).check()


def test_download_acima_do_limite(monkeypatch):
    import httpx

    from hub import rede

    monkeypatch.setattr(files, "ARQUIVO_MAX_GB", 2 / 1024**2)  # 2 MB
    transporte = httpx.MockTransport(lambda req: httpx.Response(200, content=b"a" * (5 << 20)))
    original = rede.cliente_http
    monkeypatch.setattr(files, "cliente_http", lambda **kw: original(transport=transporte, **kw))
    with pytest.raises(ConnectorError, match="HUB_ARQUIVO_MAX_GB"):
        FileSource({"url": "https://exemplo.com.br/grande.csv"}).check()
