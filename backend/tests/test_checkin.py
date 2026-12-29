"""Check-in das instalações próprias: o que é enviado, quando, e que nunca derruba o worker."""

from __future__ import annotations

import json

import httpx
import pytest
from conftest import requires_pg
from sqlalchemy import text


def _cliente(chamadas: list, status: int = 200) -> httpx.Client:
    def responder(req: httpx.Request) -> httpx.Response:
        chamadas.append({"url": str(req.url), "headers": dict(req.headers), "corpo": json.loads(req.content)})
        return httpx.Response(status, json={"ok": True})

    return httpx.Client(transport=httpx.MockTransport(responder))


def _edicao(valor: str) -> None:
    from hub.db import session_scope

    with session_scope() as s:
        s.execute(
            text(
                "insert into rowstream.config (chave, valor) values ('edicao', cast(:v as jsonb)) "
                "on conflict (chave) do update set valor = excluded.valor"
            ),
            {"v": json.dumps(valor)},
        )


@requires_pg
def test_community_anonimo_e_diario(db, monkeypatch):
    from hub.engine.checkin import talvez_enviar

    monkeypatch.delenv("HUB_LICENSE_KEY", raising=False)
    monkeypatch.delenv("HUB_CHECKIN", raising=False)
    _edicao("community")
    chamadas: list = []
    assert talvez_enviar(_cliente(chamadas)) == "diario"
    corpo = chamadas[0]["corpo"]["p"]
    assert set(corpo) == {"instancia_id", "evento", "versao"}  # nada que identifique o cliente
    assert "apikey" not in chamadas[0]["headers"]  # o endereço público põe a chave (não duplicar)
    assert talvez_enviar(_cliente(chamadas)) == "em dia" and len(chamadas) == 1  # uma vez por dia


@requires_pg
def test_community_pode_desligar_licenca_nao(db, monkeypatch):
    from hub.engine.checkin import desligado, talvez_enviar

    _edicao("community")
    monkeypatch.setenv("HUB_CHECKIN", "desligado")
    monkeypatch.delenv("HUB_LICENSE_KEY", raising=False)
    chamadas: list = []
    assert talvez_enviar(_cliente(chamadas)) == "desligado" and not chamadas
    monkeypatch.setenv("HUB_LICENSE_KEY", "HUBL1.x.y")
    assert not desligado()


@requires_pg
def test_licenca_ativa_com_contadores_e_falha_nao_quebra(db, monkeypatch):
    from hub.db import session_scope
    from hub.engine.checkin import hash_da_chave, talvez_enviar

    _edicao("autogerida")
    monkeypatch.setenv("HUB_LICENSE_KEY", "HUBL1.chave.teste")
    with session_scope() as s:
        s.execute(
            text(
                "insert into rowstream.config (chave, valor) values ('licenca', "
                '\'{"cliente": "Loja X", "plano": "profissional", "expira_em": "2027-12-31"}\')'
            )
        )
    falhas: list = []
    assert talvez_enviar(_cliente(falhas, status=503)) == "falhou"
    assert talvez_enviar(_cliente(falhas)) == "aguardando nova tentativa" and len(falhas) == 1
    with session_scope() as s:  # simula uma hora depois
        sql = "update rowstream.config set valor = valor - 'ultima_tentativa' where chave = 'checkin'"
        s.execute(text(sql))
    chamadas: list = []
    assert talvez_enviar(_cliente(chamadas)) == "ativacao"
    corpo = chamadas[0]["corpo"]["p"]
    assert corpo["licenca_hash"] == hash_da_chave("HUBL1.chave.teste") and "HUBL1" not in json.dumps(corpo)
    assert corpo["cliente"] == "Loja X" and corpo["plano"] == "profissional"
    assert set(corpo["contadores"]) == {"organizacoes", "usuarios", "conexoes", "execucoes_24h"}
    assert talvez_enviar(_cliente(chamadas)) == "em dia"


@requires_pg
def test_nuvem_nao_faz_checkin(db):
    from hub.engine.checkin import talvez_enviar

    chamadas: list = []
    assert talvez_enviar(_cliente(chamadas)) == "nuvem" and not chamadas


def test_sem_banco_nao_levanta(monkeypatch):
    from hub.engine import checkin

    def quebra():
        raise RuntimeError("sem banco")

    monkeypatch.setattr(checkin, "session_scope", quebra)
    assert checkin.talvez_enviar() == "erro"


@pytest.mark.parametrize("valor", ["desligado", "off", "0"])
def test_variantes_de_desligar(monkeypatch, valor):
    from hub.engine.checkin import desligado

    monkeypatch.setenv("HUB_CHECKIN", valor)
    monkeypatch.delenv("HUB_LICENSE_KEY", raising=False)
    assert desligado()


def test_cabecalhos_so_direto_no_supabase():
    from hub.engine.checkin import cabecalhos

    assert "apikey" not in cabecalhos("https://rowstream.com.br/api/checkin", "k")
    direto = cabecalhos("https://x.supabase.co/rest/v1/rpc/registrar_checkin", "k")
    assert direto["apikey"] == "k" and direto["Content-Profile"] == "rowstream_cloud"  # schema-da-nuvem
