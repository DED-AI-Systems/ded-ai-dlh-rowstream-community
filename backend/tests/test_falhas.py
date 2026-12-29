"""Falhas e recuperação do motor: o que repete sozinho, o que não repete, worker interrompido e
reprocessar a mesma janela sem duplicar no destino."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import timedelta

import pytest
from conftest import requires_pg
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

ORG = "10000000-0000-0000-0000-0000000000fa"


# ------------------------------------------------------------------ sem banco
def test_o_que_e_passageiro():
    import httpx

    from hub.connectors.base import ConnectorError
    from hub.engine.tentativas import transitorio

    assert transitorio(OperationalError("select 1", {}, Exception("connection refused")))
    assert transitorio(httpx.ConnectTimeout("timeout"))
    assert transitorio(TimeoutError())
    assert transitorio(ConnectorError("A API continuou falhando (503) depois de 5 tentativas."))
    try:
        try:
            raise ConnectionResetError("reset")
        except ConnectionResetError as e:
            raise ConnectorError("não consegui ler a tabela") from e
    except ConnectorError as e:
        assert transitorio(e)  # a causa é passageira
    assert not transitorio(ConnectorError("Usuário ou senha incorretos."))
    assert not transitorio(ValueError("coluna não existe"))


def test_espera_cresce_e_tem_limite():
    from hub.engine.tentativas import MAX_TENTATIVAS, espera

    assert espera(1, 0.5) == timedelta(minutes=1)
    assert espera(2, 0.5) == timedelta(minutes=4)
    assert espera(1, 0) < espera(1, 1)  # a variação evita que todas voltem no mesmo segundo
    assert MAX_TENTATIVAS == 3


# ------------------------------------------------------------------ com banco
def _conexao(db, tmp_path, primary_key=("id",)):
    """Instalação própria (sem créditos), origem SQLite com 2 pedidos e destino SQLite."""
    from hub.connectors.registry import publish_catalog
    from hub.db import session_scope

    origem = tmp_path / "origem.sqlite"
    con = sqlite3.connect(origem)
    con.executescript("""create table pedidos (id integer primary key, cliente text, valor numeric);
                         insert into pedidos values (1, 'Padaria', 10), (2, 'Mercado', 20);""")
    con.commit()
    con.close()
    destino = tmp_path / "destino.sqlite"
    with session_scope() as s:
        publish_catalog(s)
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
            {"o": ORG, "c": json.dumps({"path": destino.as_posix()})},
        ).scalar()
        streams = json.dumps(
            [
                {
                    "name": "pedidos",
                    "selected": True,
                    "sync_mode": "incremental",
                    "cursor": "id",
                    "primary_key": list(primary_key),
                }
            ]
        )
        c = conn.execute(
            text("""insert into rowstream.conexoes (organizacao_id, nome, fonte_id, destino_id, streams)
                    values (:o, 'Origem → Destino', :f, :d, cast(:s as jsonb)) returning id"""),
            {"o": ORG, "f": f, "d": d, "s": streams},
        ).scalar()
    return c, destino


def _rodar(db, conexao):
    with db.begin() as conn:
        conn.execute(
            text("insert into rowstream.execucoes (conexao_id, organizacao_id) values (:c, :o)"),
            {"c": conexao, "o": ORG},
        )
    from hub.engine.worker import process_once

    process_once()


def _execucoes(db, conexao):
    with db.connect() as conn:
        return conn.execute(
            text("""select status, gatilho, tentativa, executar_apos > now() as esperando, erro
                    from rowstream.execucoes where conexao_id = :c order by criada_em, tentativa"""),
            {"c": conexao},
        ).all()


class _FonteFora:
    """Uma fonte que cai no meio da leitura, como um banco reiniciando."""

    def __init__(self, erro):
        self.erro = erro

    def read(self, spec, state):
        raise self.erro
        yield  # pragma: no cover

    def close(self):
        pass


@requires_pg
def test_falha_passageira_tenta_de_novo_com_espera(db, tmp_path, monkeypatch):
    from hub.engine import runner
    from hub.engine.worker import process_once

    c, _ = _conexao(db, tmp_path)
    queda = OperationalError("select", {}, Exception("server closed the connection unexpectedly"))
    monkeypatch.setattr(runner, "build_source", lambda s, f: _FonteFora(queda))
    _rodar(db, c)
    e = _execucoes(db, c)
    assert [(x.status, x.gatilho, x.tentativa, x.esperando) for x in e] == [
        ("falhou", "manual", 1, None),
        ("pendente", "nova_tentativa", 2, True),
    ]
    process_once()  # ainda na espera: a fila não pega
    assert _execucoes(db, c)[1].status == "pendente"

    for _ in (2, 3):  # a espera passou: roda e falha de novo
        with db.begin() as conn:
            conn.execute(text("update rowstream.execucoes set executar_apos = now() - interval '1 second'"))
        process_once()
    e = _execucoes(db, c)
    assert [x.tentativa for x in e] == [1, 2, 3] and all(x.status == "falhou" for x in e)  # para na 3ª


@requires_pg
def test_erro_de_configuracao_nao_repete(db, tmp_path, monkeypatch):
    from hub.connectors.base import ConnectorError
    from hub.engine import runner

    c, _ = _conexao(db, tmp_path)
    monkeypatch.setattr(runner, "build_source", lambda s, f: _FonteFora(ConnectorError("Usuário ou senha incorretos.")))
    _rodar(db, c)
    assert [(x.status, x.tentativa) for x in _execucoes(db, c)] == [("falhou", 1)]


@requires_pg
def test_worker_interrompido_volta_para_a_fila(db, tmp_path):
    from hub.engine.worker import recover_stale

    c, _ = _conexao(db, tmp_path)
    with db.begin() as conn:
        conn.execute(
            text("""insert into rowstream.execucoes (conexao_id, organizacao_id, status, iniciada_em)
                    values (:c, :o, 'executando', now() - interval '7 hours')"""),
            {"c": c, "o": ORG},
        )
    recover_stale()
    e = _execucoes(db, c)
    assert [(x.status, x.tentativa) for x in e] == [("falhou", 1), ("pendente", 2)]
    assert "interrompido" in e[0].erro


@requires_pg
def test_reprocessar_a_mesma_janela_nao_duplica(db, tmp_path):
    c, destino = _conexao(db, tmp_path)
    _rodar(db, c)
    with db.begin() as conn:  # alguém zera o estado e manda ler tudo de novo
        conn.execute(text("delete from rowstream.estados_stream where conexao_id = :c"), {"c": c})
    _rodar(db, c)
    assert [x.status for x in _execucoes(db, c)] == ["ok", "ok"]
    con = sqlite3.connect(destino)
    tabelas = [r[0] for r in con.execute("select name from sqlite_master where type = 'table'")]
    [tabela] = [t for t in tabelas if "pedidos" in t]
    assert con.execute(f'select count(*), count(distinct id) from "{tabela}"').fetchone() == (2, 2)
    con.close()


@pytest.mark.parametrize("pk", [()])
@requires_pg
def test_sem_chave_o_reprocesso_acrescenta(db, tmp_path, pk):
    """Documenta o limite: sem chave primária o incremental só acrescenta (o painel avisa)."""
    c, destino = _conexao(db, tmp_path, primary_key=pk)
    _rodar(db, c)
    with db.begin() as conn:
        conn.execute(text("delete from rowstream.estados_stream where conexao_id = :c"), {"c": c})
    _rodar(db, c)
    con = sqlite3.connect(destino)
    [tabela] = [r[0] for r in con.execute("select name from sqlite_master where type = 'table'") if "pedidos" in r[0]]
    assert con.execute(f'select count(*) from "{tabela}"').fetchone()[0] == 4
    con.close()
    assert uuid.UUID(str(c))
