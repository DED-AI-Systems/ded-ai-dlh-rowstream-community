"""Conectores como entrada não confiável: arquivos locais, rede interna, cursores, nomes de colunas
e ZIPs."""

from __future__ import annotations

import zipfile
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pyarrow as pa
import pytest

from hub.connectors.base import ConnectorError, colunas_unicas


# ------------------------------------------------------------------ arquivos locais
def test_arquivo_local_so_dentro_da_pasta(tmp_path, monkeypatch):
    from hub.rede import caminho_local

    pasta = tmp_path / "dados"
    pasta.mkdir()
    (pasta / "ok.csv").write_text("a\n1\n")
    monkeypatch.setenv("HUB_PASTA_ARQUIVOS", str(pasta))
    assert caminho_local(str(pasta / "ok.csv")) == (pasta / "ok.csv").resolve()
    for fora in ("/etc/passwd", str(pasta / ".." / "segredo.txt"), "~/.ssh/id_rsa"):
        with pytest.raises(ConnectorError, match="Só arquivos dentro"):
            caminho_local(fora)
    (pasta / "atalho").symlink_to("/etc")  # link para fora também não passa
    with pytest.raises(ConnectorError):
        caminho_local(str(pasta / "atalho" / "passwd"))


def test_sem_pasta_nao_aceita_caminho_local(monkeypatch):
    from hub.connectors.sources.files import FileSource

    monkeypatch.setenv("HUB_PASTA_ARQUIVOS", "")
    with pytest.raises(ConnectorError, match="Caminho local não é aceito"):
        FileSource({"url": "/etc/passwd"}).check()


# ------------------------------------------------------------------ rede interna
@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost:8080/x",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "http://192.168.1.10/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://0.0.0.0/",
    ],
)
def test_rede_interna_bloqueada(url, monkeypatch):
    from hub.rede import checar_url

    monkeypatch.setenv("HUB_REDE_INTERNA", "bloqueada")
    with pytest.raises(ConnectorError, match="rede interna"):
        checar_url(url)


def test_rede_publica_e_instalacao_propria(monkeypatch):
    from hub.rede import checar_url

    monkeypatch.setenv("HUB_REDE_INTERNA", "bloqueada")
    checar_url("https://8.8.8.8/dados")  # endereço público passa
    with pytest.raises(ConnectorError, match="http"):
        checar_url("file:///etc/passwd")
    monkeypatch.setenv("HUB_REDE_INTERNA", "liberada")  # instalação própria integra a rede do cliente
    checar_url("http://10.0.0.5/")


def test_redirecionamento_para_rede_interna(monkeypatch):
    from hub.rede import cliente_http

    monkeypatch.setenv("HUB_REDE_INTERNA", "bloqueada")

    def responder(req: httpx.Request) -> httpx.Response:
        if req.url.host == "8.8.8.8":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, text="segredo")

    with (
        cliente_http(transport=httpx.MockTransport(responder), follow_redirects=True) as c,
        pytest.raises(ConnectorError, match="rede interna"),
    ):
        c.get("https://8.8.8.8/arquivo.csv")


def test_banco_em_rede_interna(monkeypatch):
    from hub.connectors.sources.sql import PostgresSource

    monkeypatch.setenv("HUB_REDE_INTERNA", "bloqueada")
    src = PostgresSource({"host": "127.0.0.1", "port": 5432, "database": "x", "username": "u", "password": "p"})
    with pytest.raises(ConnectorError, match="rede interna"):
        src.engine()


# ------------------------------------------------------------------ cursor incremental da API
def test_cursor_compara_pelo_valor():
    from hub.connectors.sources.rest import DeclarativeRestSource, _ordem

    assert _ordem(100) > _ordem(99) and _ordem("100") > _ordem("99") and _ordem("10") > _ordem(9)
    assert _ordem(-5) < _ordem(2) and _ordem("1.5") < _ordem(2)
    assert _ordem("2026-12-01T10:00:00-03:00") > _ordem("2026-12-01T12:00:00Z")  # 13h UTC > 12h UTC
    assert _ordem(datetime(2026, 1, 1, tzinfo=UTC).isoformat()) < _ordem("2026-01-02")
    assert _ordem(Decimal("99.5")) < _ordem(100)
    assert DeclarativeRestSource._max_cursor([{"id": 9}, {"id": 10}, {"id": 99}], "id", None) == 99
    assert DeclarativeRestSource._max_cursor([{"id": 100}, {"id": 101}], "id", "99") == 101  # estado antigo em texto


# ------------------------------------------------------------------ nomes de colunas
def test_colunas_que_colidem_no_destino():
    t = pa.table({"a-b": [1], "a_b": [2], "A B": [3], "c": [4]})
    assert colunas_unicas(t).column_names == ["a-b", "a_b_2", "a_b_3", "c"]
    longo = "x" * 70
    t = pa.table({longo + "1": [1], longo + "2": [2]})  # iguais depois de cortar em 60
    assert colunas_unicas(t).column_names == [longo + "1", "x" * 56 + "_2"]
    t = pa.table({"id": [1], "nome": ["a"]})
    assert colunas_unicas(t) is t  # sem colisão, nada muda


# ------------------------------------------------------------------ ZIP
def _info(nome: str, tamanho: int, compactado: int) -> zipfile.ZipInfo:
    i = zipfile.ZipInfo(nome)
    i.file_size, i.compress_size = tamanho, compactado
    return i


def test_zip_com_limites(monkeypatch):
    from hub.connectors.sources import files

    files._checar_zip([_info("a.csv", 10_000, 4_000)])
    with pytest.raises(ConnectorError, match="malicioso"):
        files._checar_zip([_info("bomba.csv", 500 * 1024**2, 1024)])
    monkeypatch.setattr(files, "ZIP_MAX_ARQUIVOS", 2)
    with pytest.raises(ConnectorError, match="limite"):
        files._checar_zip([_info(f"{i}.csv", 10, 10) for i in range(3)])
    monkeypatch.setattr(files, "ZIP_MAX_GB", 0.000001)
    with pytest.raises(ConnectorError, match="GB"):
        files._checar_zip([_info("a.csv", 10_000, 9_000)])


def test_credenciais_so_vao_para_o_endereco_da_api(monkeypatch):
    from hub import rede
    from hub.connectors.sources import rest
    from hub.connectors.sources.rest import DeclarativeRestSource

    definicao = {
        "base_url": "https://api.empresa.com.br",
        "auth": {"type": "api_key", "name": "X-API-Key", "value": "segredo"},
        "streams": [{"name": "pedidos", "path": "/v1/pedidos"}],
    }
    src = DeclarativeRestSource.from_definition("t", definicao)({})
    vistos = []

    def responder(req):
        vistos.append((req.url.host, req.headers.get("x-api-key")))
        return httpx.Response(200, json=[])

    transporte = httpx.MockTransport(responder)
    monkeypatch.setattr(rest, "cliente_http", lambda **kw: rede.cliente_http(transport=transporte, **kw))
    cliente = src.client()
    cliente.get("/v1/pedidos")
    cliente.get("https://outro-endereco.com/pagina2")  # "próxima página" apontando para fora
    assert vistos == [("api.empresa.com.br", "segredo"), ("outro-endereco.com", None)]
