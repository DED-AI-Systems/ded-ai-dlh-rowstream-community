"""Segunda auditoria: isolamento por organização, destinos na rede interna, gravação local,
releitura da mesma janela no lakehouse, sinal de vida da execução e nomes nos destinos."""

from __future__ import annotations

import json
import sqlite3

import pyarrow as pa
import pytest
from conftest import requires_pg
from sqlalchemy import text

from hub.connectors.base import ConnectorError, WriteContext


# ------------------------------------------------------------------ isolamento por organização
def test_isolamento_fecha_rede_arquivos_e_role_da_plataforma(tmp_path, monkeypatch):
    from hub import rede
    from hub.connectors.destinations.lakehouse import LakehouseDestination
    from hub.connectors.sources.files import FileSource

    monkeypatch.setenv("HUB_PASTA_ARQUIVOS", str(tmp_path))
    monkeypatch.setenv("HUB_REDE_INTERNA", "liberada")
    rede.ativar_isolamento("teste")
    assert rede.isolado() and rede.rede_bloqueada()
    with pytest.raises(ConnectorError, match="Caminho local"):
        rede.caminho_local(str(tmp_path / "a.csv"))
    with pytest.raises(ConnectorError, match="pasta local"):
        rede.caminho_escrita(str(tmp_path / "lake"))
    with pytest.raises(ConnectorError, match="rede interna"):
        rede.checar_host("127.0.0.1", 5432)
    # S3 só com a chave da organização: a role da plataforma enxerga o bronze de todas.
    with pytest.raises(ConnectorError, match="access key"):
        FileSource({"url": "s3://bronze-da-plataforma/hub/outra_org/x.parquet"})._s3()
    with pytest.raises(ConnectorError, match="access key"):
        LakehouseDestination({"uri": "s3://bronze-da-plataforma/hub"}).store()
    assert rede.credenciais_aws({"aws_access_key_id": "AKIA", "aws_secret_access_key": "x"})["aws_access_key_id"]
    # O refine grava o bronze da própria plataforma: só o código dela passa plataforma=True.
    assert LakehouseDestination({"uri": "s3://bronze-da-plataforma/hub"}, plataforma=True).store().bucket
    with pytest.raises(ConnectorError, match="access key"):
        LakehouseDestination({"uri": "s3://b/hub", "plataforma": True}).store()  # pela configuração, não


def test_variavel_liga_o_isolamento(monkeypatch):
    from hub import rede

    monkeypatch.setenv("HUB_ISOLAMENTO", "organizacao")
    assert rede.isolado() and rede.rede_bloqueada()
    monkeypatch.setenv("HUB_ISOLAMENTO", "")
    assert not rede.isolado()


# ------------------------------------------------------------------ destinos na rede interna
@pytest.mark.parametrize(
    ("chave", "config"),
    [
        ("postgres_destino", {"host": "127.0.0.1", "port": 5432, "database": "d", "username": "u", "password": "p"}),
        ("mysql_destino", {"host": "10.0.0.5", "port": 3306, "database": "d", "username": "u", "password": "p"}),
        ("sqlserver_destino", {"host": "192.168.1.9", "database": "d", "username": "u", "password": "p"}),
        ("oracle_destino", {"host": "169.254.169.254", "service_name": "x", "username": "u", "password": "p"}),
        ("mongodb_destino", {"uri": "mongodb://u:p@db.publico.com.br,10.1.2.3:27017/?authSource=admin"}),
    ],
)
def test_destinos_nao_alcancam_rede_interna(chave, config, monkeypatch):
    import socket

    from hub.connectors.registry import destination_class

    monkeypatch.setenv("HUB_REDE_INTERNA", "bloqueada")
    publico = socket.getaddrinfo

    def resolver(host, *a, **k):  # o nome público resolve para um IP público, sem DNS de verdade
        return [(0, 0, 0, "", ("8.8.8.8", 0))] if host == "db.publico.com.br" else publico(host, *a, **k)

    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    dest = destination_class(chave)(config)
    with pytest.raises(ConnectorError, match="rede interna"):
        dest.cliente() if chave == "mongodb_destino" else dest.engine()


def test_destinos_gravam_so_dentro_da_pasta(tmp_path, monkeypatch):
    from hub.connectors.destinations.lakehouse import LakehouseDestination
    from hub.connectors.destinations.sql import SqliteDestination
    from hub.connectors.sources.sql import SqliteSource

    pasta = tmp_path / "dados"
    pasta.mkdir()
    monkeypatch.setenv("HUB_PASTA_ARQUIVOS", str(pasta))
    with pytest.raises(ConnectorError, match="gravados"):
        SqliteDestination({"path": str(tmp_path / "fora.sqlite")}).url()
    with pytest.raises(ConnectorError, match="gravados"):
        SqliteDestination({"path": str(pasta / ".." / "fora.sqlite")}).url()
    with pytest.raises(ConnectorError, match="gravados"):
        LakehouseDestination({"uri": "/etc/rowstream"}).store()
    with pytest.raises(ConnectorError, match="lidos"):
        SqliteSource({"path": "/etc/passwd"}).url()
    assert SqliteDestination({"path": "saida/hub.sqlite"}).url() == f"sqlite:///{pasta / 'saida' / 'hub.sqlite'}"
    assert LakehouseDestination({"uri": str(pasta / "lake")}).store().uri == str(pasta / "lake")


def test_nome_de_coluna_vazio_no_postgres():
    from hub.connectors.destinations.postgres import ident

    assert ident("Ação Total") == '"a_o_total"'
    assert ident("€€€").startswith('"c_') and ident("€€€") == ident("€€€") and ident("€€€") != ident("$$$")


# ------------------------------------------------------------------ releitura da mesma janela
def _ctx(run, lote, modo="incremental"):
    return WriteContext(
        client_id="o",
        client_slug="padaria",
        connection_id="c",
        connection_slug="erp",
        stream="pedidos",
        sync_mode=modo,
        primary_key=[],
        run_id=run,
        dt="2026-12-29",
        source_connector="sqlite",
        lote=lote,
    )


def test_lakehouse_relida_substitui_a_janela(tmp_path, monkeypatch):
    import pyarrow.parquet as pq

    from hub.connectors.destinations.lakehouse import LakehouseDestination

    monkeypatch.setenv("HUB_PASTA_ARQUIVOS", str(tmp_path))
    dest = LakehouseDestination({"uri": str(tmp_path / "lake")})
    t = pa.table({"id": [1, 2]})

    def gravar(run, lote):
        w = dest.open_stream(_ctx(run, lote), t.schema)
        w.write(t)
        w.close()

    gravar("aaaaaaaa", "1111111111")  # 1ª tentativa gravou, mas caiu antes de salvar o estado
    gravar("bbbbbbbb", "1111111111")  # nova tentativa relê a mesma janela
    gravar("cccccccc", "2222222222")  # execução seguinte, janela nova: acrescenta
    part = tmp_path / "lake" / "padaria" / "erp" / "pedidos" / "dt=2026-12-29"
    nomes = sorted(p.name for p in part.glob("*.parquet"))
    assert nomes == ["part-bbbbbbbb-1111111111-00000.parquet", "part-cccccccc-2222222222-00000.parquet"]
    assert sum(pq.read_table(part / n).num_rows for n in nomes) == 4


def test_lote_depende_da_janela():
    from types import SimpleNamespace

    from hub.engine.runner import lote

    c = SimpleNamespace(id="x")
    assert lote(c, "pedidos", {"cursor": 10}) == lote(c, "pedidos", {"cursor": 10})
    assert lote(c, "pedidos", {"cursor": 10}) != lote(c, "pedidos", {"cursor": 11})
    assert lote(c, "pedidos", {}) != lote(c, "clientes", {})


# ------------------------------------------------------------------ com banco
ORG = "10000000-0000-0000-0000-0000000000ab"


def _base(db, tmp_path, nomes=("ERP",)):
    from hub.connectors.registry import publish_catalog
    from hub.db import session_scope

    origem = tmp_path / "origem.sqlite"
    con = sqlite3.connect(origem)
    con.executescript("create table pedidos (id integer primary key, v int); insert into pedidos values (1, 1);")
    con.commit()
    con.close()
    with session_scope() as s:
        publish_catalog(s)
    ids = []
    with db.begin() as conn:
        conn.execute(text("insert into rowstream.config (chave, valor) values ('edicao', '\"community\"')"))
        conn.execute(text("insert into rowstream.organizacoes (id, nome) values (:o, 'Padaria')"), {"o": ORG})
        f = conn.execute(
            text("""insert into rowstream.fontes (organizacao_id, nome, conector, config)
                    values (:o, 'Origem', 'sqlite', cast(:c as jsonb)) returning id"""),
            {"o": ORG, "c": json.dumps({"path": origem.as_posix()})},
        ).scalar()
        d = conn.execute(
            text("""insert into rowstream.destinos (organizacao_id, nome, conector, config)
                    values (:o, 'Destino', 'sqlite_destino', cast(:c as jsonb)) returning id"""),
            {"o": ORG, "c": json.dumps({"path": (tmp_path / "destino.sqlite").as_posix()})},
        ).scalar()
        streams = json.dumps([{"name": "pedidos", "selected": True, "sync_mode": "full_refresh"}])
        for i, nome in enumerate(nomes):
            ids.append(
                conn.execute(
                    text("""insert into rowstream.conexoes
                              (organizacao_id, nome, fonte_id, destino_id, streams, criada_em)
                            values (:o, :n, :f, :d, cast(:s as jsonb), now() + make_interval(secs => :i))
                            returning id"""),
                    {"o": ORG, "n": nome, "f": f, "d": d, "s": streams, "i": i},
                ).scalar()
            )
    return ids


@requires_pg
def test_conexoes_com_o_mesmo_nome_nao_dividem_a_tabela(db, tmp_path):
    from hub.db import session_scope
    from hub.engine.runner import slug_da_conexao
    from hub.models import Conexao

    primeira, segunda = _base(db, tmp_path, ("ERP", "erp"))
    with session_scope() as s:
        assert slug_da_conexao(s, s.get(Conexao, primeira)) == "erp"  # a que já existia não muda
        assert slug_da_conexao(s, s.get(Conexao, segunda)) == f"erp_{str(segunda)[:6]}"


@requires_pg
def test_sinal_de_vida_evita_recuperar_execucao_longa(db, tmp_path):
    from hub.engine.worker import recover_stale

    [c] = _base(db, tmp_path)
    with db.begin() as conn:
        # Começou há 8 horas, mas mandou sinal agora: está viva.
        conn.execute(
            text("""insert into rowstream.execucoes (conexao_id, organizacao_id, status, iniciada_em, batimento_em)
                    values (:c, :o, 'executando', now() - interval '8 hours', now())"""),
            {"c": c, "o": ORG},
        )
        # Começou há 20 minutos e o sinal parou há 15: abandonada.
        conn.execute(
            text("""insert into rowstream.execucoes (conexao_id, organizacao_id, status, iniciada_em, batimento_em)
                    values (:c, :o, 'executando', now() - interval '20 minutes', now() - interval '15 minutes')"""),
            {"c": c, "o": ORG},
        )
    recover_stale()
    with db.connect() as conn:
        linhas = conn.execute(
            text("select status, gatilho from rowstream.execucoes where conexao_id = :c order by iniciada_em"),
            {"c": c},
        ).all()
    assert sorted(tuple(x) for x in linhas) == [
        ("executando", "manual"),
        ("falhou", "manual"),
        ("pendente", "nova_tentativa"),
    ]


@requires_pg
def test_sinal_de_vida_gravado_durante_a_execucao(db, tmp_path, monkeypatch):
    from hub.engine import runner
    from hub.engine.worker import process_once

    monkeypatch.setattr(runner, "BATIMENTO_SEGUNDOS", 0.05)
    [c] = _base(db, tmp_path)
    original = runner._run_execution

    def devagar(session, execucao):
        import time

        time.sleep(0.4)
        return original(session, execucao)

    monkeypatch.setattr(runner, "_run_execution", devagar)
    with db.begin() as conn:
        conn.execute(
            text("insert into rowstream.execucoes (conexao_id, organizacao_id) values (:c, :o)"),
            {"c": c, "o": ORG},
        )
    process_once()
    with db.connect() as conn:
        st, batimento = conn.execute(
            text("select status, batimento_em from rowstream.execucoes where conexao_id = :c"), {"c": c}
        ).one()
    assert st == "ok" and batimento is not None


@requires_pg
def test_worker_na_edicao_cloud_liga_o_isolamento(db):
    from hub import rede
    from hub.engine.worker import garantir_isolamento

    garantir_isolamento()  # banco sem 'edicao' = cloud
    assert rede.isolado()


# ------------------------------------------------------------------ terceira auditoria
def test_nomes_fisicos_levam_a_organizacao_no_cloud():
    from types import SimpleNamespace

    from hub import rede
    from hub.engine.runner import nomes_fisicos

    a = SimpleNamespace(
        organizacao_id="aaaaaaaa-1111-0000-0000-000000000000", organizacao=SimpleNamespace(nome="Padaria")
    )
    b = SimpleNamespace(
        organizacao_id="bbbbbbbb-2222-0000-0000-000000000000", organizacao=SimpleNamespace(nome="Padaria!")
    )
    assert nomes_fisicos(a, "erp") == nomes_fisicos(b, "erp") == ("padaria", "erp")  # instalação própria: como sempre
    rede.ativar_isolamento("teste")
    import hashlib

    ca = hashlib.sha256(a.organizacao_id.encode()).hexdigest()[:12]
    assert nomes_fisicos(a, "erp") == (f"padaria_{ca}", f"o{ca}_erp")
    assert nomes_fisicos(a, "erp") != nomes_fisicos(b, "erp")


def test_nomes_longos_nao_colidem_no_cloud():
    from hub import rede
    from hub.connectors.destinations.postgres import ident
    from hub.connectors.destinations.sql import nome

    longo = "o0123456789ab_conexao_com_nome_bem_comprido__"
    assert nome(longo + "pedidos_do_mes", 30) == nome(longo + "pedidos_do_ano", 30)  # o corte de sempre
    rede.ativar_isolamento("teste")
    n1, n2 = nome(longo + "pedidos_do_mes", 30), nome(longo + "pedidos_do_ano", 30)
    assert n1 != n2 and len(n1) <= 30 and len(n2) <= 30
    i1, i2 = ident("x" * 70 + "_a"), ident("x" * 70 + "_b")
    assert i1 != i2 and len(i1) <= 65


ORG_B = "10000000-0000-0000-0000-0000000000bc"


class _FonteFixa:
    def __init__(self, linhas):
        self.linhas = linhas

    def read(self, spec, state):
        from hub.connectors.base import ReadBatch

        yield ReadBatch(pa.table({"id": [r[0] for r in self.linhas], "v": [r[1] for r in self.linhas]}), None)

    def close(self):
        pass


@requires_pg
def test_duas_organizacoes_no_mesmo_banco_de_destino(db, monkeypatch):
    """Cloud: A e B apontam para o mesmo PostgreSQL, com conexão e stream de mesmo nome."""
    import os

    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    from hub import rede
    from hub.connectors.destinations import postgres
    from hub.connectors.registry import publish_catalog
    from hub.db import session_scope
    from hub.engine import runner
    from hub.engine.worker import process_once

    url = make_url(os.environ["HUB_TEST_DATABASE_URL"])
    monkeypatch.setattr(postgres, "checar_host", lambda *a: None)  # o banco de teste é local
    rede.ativar_isolamento("teste")
    with create_engine(url).begin() as conn:  # o schema de destino ("hub") começa vazio
        conn.execute(text("drop schema if exists hub cascade"))
    with session_scope() as s:
        publish_catalog(s)
    cfg = json.dumps(
        {
            "host": url.host,
            "port": url.port,
            "database": url.database,
            "username": url.username,
            "password": url.password or "sem-senha",  # o campo é obrigatório; com trust qualquer uma serve
        }
    )
    conexoes = {}
    with db.begin() as conn:
        for org, nome in ((ORG, "Padaria"), (ORG_B, "Padaria")):  # até o nome da organização é igual
            conn.execute(text("insert into rowstream.organizacoes (id, nome) values (:o, :n)"), {"o": org, "n": nome})
            f = conn.execute(
                text("""insert into rowstream.fontes (organizacao_id, nome, conector, config)
                        values (:o, 'ERP', 'sqlite', '{}') returning id"""),
                {"o": org},
            ).scalar()
            d = conn.execute(
                text("""insert into rowstream.destinos (organizacao_id, nome, conector, config)
                        values (:o, 'Banco', 'postgres_destino', cast(:c as jsonb)) returning id"""),
                {"o": org, "c": cfg},
            ).scalar()
            conexoes[org] = conn.execute(
                text("""insert into rowstream.conexoes (organizacao_id, nome, fonte_id, destino_id, streams)
                        values (:o, 'ERP', :f, :d, '[{"name": "pedidos", "selected": true, "sync_mode": "full_refresh"}]')
                        returning id"""),
                {"o": org, "f": f, "d": d},
            ).scalar()
            # No Cloud o processo padrão vai pelo Airflow; aqui o worker roda direto.
            conn.execute(
                text("update rowstream.processos set orquestrador = 'worker' where conexao_id = :c"),
                {"c": conexoes[org]},
            )
    fontes = {ORG: _FonteFixa([(1, 10), (2, 20)]), ORG_B: _FonteFixa([(9, 90)])}
    monkeypatch.setattr(runner, "build_source", lambda s, f: fontes[str(f.organizacao_id)])

    def rodar(org):
        with db.begin() as conn:
            conn.execute(
                text("insert into rowstream.execucoes (conexao_id, organizacao_id) values (:c, :o)"),
                {"c": conexoes[org], "o": org},
            )
        process_once()

    rodar(ORG)
    rodar(ORG_B)
    fontes[ORG] = _FonteFixa([(3, 30)])
    rodar(ORG)  # novo full refresh de A: B não pode mudar
    with create_engine(url).connect() as conn:
        st = conn.execute(text("select status, erro from rowstream.execucoes")).all()
        assert all(x.status == "ok" for x in st), st
        tabelas = sorted(
            r[0]
            for r in conn.execute(
                text("select table_name from information_schema.tables where table_name like '%pedidos'")
            )
        )
        assert len(tabelas) == 2
        dados = {t: sorted(conn.execute(text(f'select id from hub."{t}"')).scalars()) for t in tabelas}
    assert sorted(dados.values()) == [[3], [9]]


@requires_pg
def test_recuperacao_com_dois_workers_cria_uma_tentativa_so(db, tmp_path):
    import threading

    from hub.engine import worker

    [c] = _base(db, tmp_path)
    with db.begin() as conn:
        conn.execute(
            text("""insert into rowstream.execucoes (conexao_id, organizacao_id, status, iniciada_em, batimento_em)
                    values (:c, :o, 'executando', now() - interval '1 hour', now() - interval '30 minutes')"""),
            {"c": c, "o": ORG},
        )
    largada = threading.Barrier(2)
    erros = []

    def recuperar():
        try:
            largada.wait()
            worker.recover_stale()
        except Exception as exc:  # noqa: BLE001
            erros.append(exc)

    ts = [threading.Thread(target=recuperar) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not erros
    with db.connect() as conn:
        linhas = conn.execute(
            text("select status, gatilho from rowstream.execucoes where conexao_id = :c"), {"c": c}
        ).all()
    assert sorted(tuple(x) for x in linhas) == [("falhou", "manual"), ("pendente", "nova_tentativa")]


@requires_pg
def test_claim_grava_inicio_e_sinal_de_vida(db, tmp_path):
    from hub.engine import worker
    from hub.models import Execucao

    worker._tem_batimento = None
    [c] = _base(db, tmp_path)
    with db.begin() as conn:
        conn.execute(
            text("insert into rowstream.execucoes (conexao_id, organizacao_id) values (:c, :o)"),
            {"c": c, "o": ORG},
        )
    eid = worker._claim(Execucao)  # o worker "cai" aqui, antes de o runner começar
    with db.begin() as conn:
        st, ini, bat = conn.execute(
            text("select status, iniciada_em, batimento_em from rowstream.execucoes where id = :i"), {"i": eid}
        ).one()
        assert st == "executando" and ini is not None and bat is not None
        conn.execute(
            text("update rowstream.execucoes set batimento_em = now() - interval '15 minutes' where id = :i"),
            {"i": eid},
        )
    worker.recover_stale()
    with db.connect() as conn:
        assert (
            conn.execute(text("select status from rowstream.execucoes where id = :i"), {"i": eid}).scalar() == "falhou"
        )


def test_erros_de_banco_sem_os_valores_das_linhas(tmp_path, monkeypatch):
    from hub.connectors.destinations.sql import SqliteDestination
    from hub.connectors.sources.sql import SqliteSource

    monkeypatch.setenv("HUB_PASTA_ARQUIVOS", str(tmp_path))
    assert SqliteDestination({"path": "a.sqlite"}).engine().hide_parameters
    assert SqliteSource({"path": str(tmp_path / "b.sqlite")}).engine().hide_parameters
