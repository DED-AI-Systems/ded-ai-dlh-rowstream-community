"""Até onde os conectores podem ir: rede, arquivos locais e a identidade AWS da plataforma.

Os conectores recebem endereços digitados por quem usa o painel, então são entrada não confiável.

Isolamento por organização (HUB_ISOLAMENTO=organizacao)
    Ligado no Rowstream Cloud, onde várias organizações dividem o mesmo worker. O worker também o
    liga sozinho ao ver que o banco é da edição cloud, mesmo sem a variável (falha fechada). Com ele:
    - rede interna bloqueada, como HUB_REDE_INTERNA=bloqueada;
    - nenhum caminho local, nem para ler (fonte "Arquivo") nem para gravar (SQLite, lakehouse em pasta);
    - S3, Glue e DynamoDB só com a access key da própria organização: a role da plataforma, que
      enxerga dados de todas, nunca é usada por um conector de cliente.

Rede (HUB_REDE_INTERNA), na instalação própria
    liberada   padrão: o cliente costuma integrar sistemas da própria rede.
    bloqueada  endereços internos (localhost, redes privadas, link-local como o 169.254.169.254 de
               metadados da nuvem, multicast, reservados) são recusados antes de conectar e em cada
               redirecionamento. Contra DNS rebinding vale também o firewall de saída da
               infraestrutura (no Cloud, o módulo egress-publica): esta checagem não o substitui.

Arquivos locais (HUB_PASTA_ARQUIVOS), na instalação própria
    Caminho local, para ler ou gravar, só dentro desta pasta (padrão /dados, o volume do docker
    compose). Vazio ou "nenhuma" desliga os caminhos locais.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import socket
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from hub.connectors.base import ConnectorError

log = logging.getLogger("hub.rede")
_DESLIGADO = ("", "nenhuma", "nenhum", "off")
_isolado_pelo_worker = False


def ativar_isolamento(motivo: str = "") -> None:
    """Liga o isolamento por organização neste processo (chamado pelo worker na edição cloud)."""
    global _isolado_pelo_worker
    if not _isolado_pelo_worker:
        log.info("isolamento por organização ligado%s", f" ({motivo})" if motivo else "")
    _isolado_pelo_worker = True


def isolado() -> bool:
    env = os.environ.get("HUB_ISOLAMENTO", "").strip().lower()
    return _isolado_pelo_worker or env in ("organizacao", "organização", "sim", "1", "on")


def rede_bloqueada() -> bool:
    env = os.environ.get("HUB_REDE_INTERNA", "liberada").strip().lower()
    return isolado() or env in ("bloqueada", "bloquear", "false", "0")


def _interno(ip: str) -> bool:
    a = ipaddress.ip_address(ip.split("%")[0])
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_reserved or a.is_unspecified


def checar_host(host: str, porta: int | None = None) -> None:
    """Recusa host que resolve (em qualquer IP, A ou AAAA) para endereço interno, se a rede está bloqueada."""
    if not rede_bloqueada() or not host:
        return
    try:
        ips = {i[4][0] for i in socket.getaddrinfo(host, porta or 443, proto=socket.IPPROTO_TCP)}
    except socket.gaierror as exc:
        raise ConnectorError(f"Não encontrei o endereço {host}.") from exc
    if any(_interno(ip) for ip in ips):
        raise ConnectorError(f"O endereço {host} é de rede interna e não é permitido no Rowstream Cloud.")


def checar_url(url: str) -> None:
    u = urlsplit(str(url))
    if u.scheme not in ("http", "https"):
        raise ConnectorError("Só endereços http:// ou https:// são aceitos.")
    checar_host(u.hostname or "", u.port)


def cliente_http(**kwargs) -> httpx.Client:
    """httpx.Client que confere cada pedido, redirecionamentos e próximas páginas incluídos."""
    ganchos = kwargs.pop("event_hooks", {}) or {}
    ganchos = {**ganchos, "request": [*ganchos.get("request", []), lambda req: checar_url(str(req.url))]}
    return httpx.Client(event_hooks=ganchos, **kwargs)


def _raiz() -> Path | None:
    if isolado():
        return None
    raiz = os.environ.get("HUB_PASTA_ARQUIVOS", "/dados").strip()
    return None if raiz.lower() in _DESLIGADO else Path(raiz).resolve()


def _dentro(caminho: str, para: str) -> Path:
    raiz = _raiz()
    if raiz is None:
        if para == "ler":
            raise ConnectorError("Caminho local não é aceito aqui: use um link https://, http:// ou s3://.")
        raise ConnectorError("Gravar em pasta local não é aceito aqui: use um bucket S3 ou um banco de dados.")
    p = Path(caminho).expanduser()
    if not p.is_absolute():
        p = raiz / p
    p = p.resolve()  # resolve links e '..', também de pastas que ainda não existem
    if p != raiz and raiz not in p.parents:
        verbo = "lidos" if para == "ler" else "gravados"
        raise ConnectorError(f"Só arquivos dentro de {raiz} podem ser {verbo}.")
    return p


def caminho_local(caminho: str) -> Path:
    """Arquivo local que um conector pode ler: dentro da pasta permitida."""
    return _dentro(caminho, "ler")


def caminho_escrita(caminho: str) -> Path:
    """Arquivo ou pasta local onde um destino pode gravar: dentro da pasta permitida."""
    return _dentro(caminho, "gravar")


def credenciais_aws(config: dict, servico: str = "S3") -> dict:
    """Argumentos do boto3 com a access key da organização. Sem ela, só fora do isolamento (role local)."""
    if config.get("aws_access_key_id"):
        return {
            "aws_access_key_id": config["aws_access_key_id"],
            "aws_secret_access_key": config.get("aws_secret_access_key"),
        }
    if isolado():
        raise ConnectorError(
            f"Para usar {servico} no Rowstream Cloud, informe a access key e a secret key da sua conta AWS."
        )
    return {}
