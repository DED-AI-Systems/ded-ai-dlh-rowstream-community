"""Baixar os dados de uma execução: acha os arquivos dela, converte e publica o link."""

from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from openpyxl import load_workbook

from hub.connectors.base import ConnectorError
from hub.engine import downloads


def _parquet(pasta, nome, n):
    pasta.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"id": list(range(n)), "nome": [f"c{i}" for i in range(n)]}), pasta / nome)


def test_locais_airflow_e_worker():
    airflow = SimpleNamespace(
        estatisticas={
            "refine": {"public.clientes": {"linhas": 3, "local": "s3://b/hub/x/dt=1"}},
            "ingest": {"public.clientes": {"linhas": 3}},
        }
    )
    worker = SimpleNamespace(estatisticas={"public.clientes": {"linhas": 3, "local": "/dados/lake/x/dt=1"}})
    banco = SimpleNamespace(estatisticas={"public.clientes": {"linhas": 3, "local": ""}})
    assert downloads.locais(airflow) == {"public.clientes": "s3://b/hub/x/dt=1"}
    assert downloads.locais(worker) == {"public.clientes": "/dados/lake/x/dt=1"}
    assert downloads.locais(banco) == {}


def test_so_os_arquivos_da_execucao(tmp_path):
    p = tmp_path / "dt=2026-12-24"
    _parquet(p, "part-aaaaaaaa-00000.parquet", 5)
    _parquet(p, "part-bbbbbbbb-00000.parquet", 7)
    _parquet(p, "part-bbbbbbbb-f00dcafe12-00001.parquet", 3)  # com o código do lote no nome
    partes = downloads._partes(str(p), "bbbbbbbb", tmp_path)
    assert (downloads._linhas(partes), len(partes)) == (10, 2)
    # Execução sem arquivo próprio: avisa, em vez de entregar os dados de outra execução.
    with pytest.raises(ConnectorError, match="substituídos"):
        downloads._partes(str(p), "cccccccc", tmp_path)


def test_formatos_em_lotes_e_esquemas_diferentes(tmp_path):
    p = tmp_path / "dt=1"
    p.mkdir()
    pq.write_table(pa.table({"id": [1, 2], "nome": ["Ação", "Pão"]}), p / "part-r-00000.parquet")
    pq.write_table(pa.table({"id": [3], "extra": [1.5]}), p / "part-r-00001.parquet")  # coluna nova
    partes = sorted(p.glob("*.parquet"))

    downloads._converter(partes, "csv", tmp_path / "a.csv")
    csv = (tmp_path / "a.csv").read_bytes()
    assert csv.startswith("\ufeff".encode()) and "Ação".encode() in csv and csv.count(b"\n") == 4

    downloads._converter(partes, "xlsx", tmp_path / "a.xlsx")
    ws = load_workbook(tmp_path / "a.xlsx")["dados"]
    assert [c.value for c in ws[1]] == ["id", "nome", "extra"] and [c.value for c in ws[2]] == [1, "Ação", None]

    downloads._converter(partes, "parquet", tmp_path / "a.parquet")
    t = pq.read_table(tmp_path / "a.parquet")
    assert t.num_rows == 3 and t.column("extra").to_pylist() == [None, None, 1.5]


def test_publicar_em_pasta(tmp_path, monkeypatch):
    cfg = SimpleNamespace(downloads_bucket="", downloads_dir=str(tmp_path / "pub"), site_url="http://hub:8080")
    monkeypatch.setattr(downloads, "settings", lambda: cfg)
    arquivo = tmp_path / "saida.csv"
    arquivo.write_bytes(b"x")
    url = downloads._publicar("org", "t1", "a.csv", arquivo, "csv")
    token = url.split("/baixar/")[1].split("/")[0]
    assert url.startswith("http://hub:8080/baixar/") and (tmp_path / "pub" / token / "a.csv").read_bytes() == b"x"


def test_excel_nao_vira_formula(tmp_path):
    p = tmp_path / "dt=1"
    p.mkdir()
    perigo = '=HYPERLINK("http://exemplo.com","clique")'
    pq.write_table(pa.table({"nota": [perigo, "-10", "texto"]}), p / "part-r-00000.parquet")
    downloads._converter(sorted(p.glob("*.parquet")), "xlsx", tmp_path / "a.xlsx")
    ws = load_workbook(tmp_path / "a.xlsx")["dados"]
    assert [(c.value, c.data_type) for c in ws["A"][1:]] == [(perigo, "s"), ("-10", "s"), ("texto", "s")]
