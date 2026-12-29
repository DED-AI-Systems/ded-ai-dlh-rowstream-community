"""Até onde os conectores podem ir: rede e arquivos locais.

Os conectores recebem endereços digitados por quem usa o painel, então são entrada não confiável.

Rede (HUB_REDE_INTERNA)
    liberada   padrão na instalação própria: o cliente costuma integrar sistemas da própria rede.
    bloqueada  no Rowstream Cloud: endereços internos (localhost, redes privadas, link-local como o
               169.254.169.254 de metadados da nuvem, multicast, reservados) são recusados antes de
               conectar e em cada redirecionamento. Contra DNS rebinding vale também o firewall de saída
               da infraestrutura: esta checagem não o substitui.

Arquivos locais (HUB_PASTA_ARQUIVOS)
    Caminho local só dentro desta pasta (padrão /dados, o volume do docker compose). Vazio (ou "nenhuma") desliga os
    caminhos locais (Rowstream Cloud): só https://, http:// e s3://.
"""

from __future__ import annotations

import ipaddress
import os
import socket
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from hub.connectors.base import ConnectorError


def rede_bloqueada() -> bool:
    return os.environ.get("HUB_REDE_INTERNA", "liberada").strip().lower() in ("bloqueada", "bloquear", "false", "0")


def _interno(ip: str) -> bool:
    a = ipaddress.ip_address(ip.split("%")[0])
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_reserved or a.is_unspecified


def checar_host(host: str, porta: int | None = None) -> None:
    """Recusa host que resolve para endereço interno, quando a rede interna está bloqueada."""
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


def caminho_local(caminho: str) -> Path:
    """Arquivo local permitido: dentro de HUB_PASTA_ARQUIVOS, depois de resolver links e '..'."""
    raiz = os.environ.get("HUB_PASTA_ARQUIVOS", "/dados").strip()
    if not raiz or raiz.lower() in ("nenhuma", "nenhum", "off"):
        raise ConnectorError("Caminho local não é aceito aqui: use um link https://, http:// ou s3://.")
    r = Path(raiz).resolve()
    p = Path(caminho).expanduser().resolve()
    if p != r and r not in p.parents:
        raise ConnectorError(f"Só arquivos dentro de {raiz} podem ser lidos. Use um link https://, http:// ou s3://.")
    return p
