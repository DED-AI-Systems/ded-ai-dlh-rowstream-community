#!/bin/sh
# Escreve a configuração do painel na subida: a mesma imagem serve qualquer instalação.
set -eu
: "${ANON_KEY:?defina ANON_KEY (o configurar.sh gera)}"
cat > /usr/share/nginx/html/config.js <<EOF
// Gerado na subida do contêiner web. A chave anon é pública: quem protege os dados é o RLS do banco.
window.__HUB_CONFIG__ = { propria: true, supabaseUrl: window.location.origin, anonKey: "${ANON_KEY}", versao: "${HUB_VERSAO_IMAGEM:-dev}" }
EOF
# Descoberta para o rowstream-mcp (agentes de IA): a API fica neste mesmo endereço.
mkdir -p /usr/share/nginx/html/.well-known
cat > /usr/share/nginx/html/.well-known/rowstream.json <<EOF
{"anonKey": "${ANON_KEY}", "schema": "rowstream", "versao": "${HUB_VERSAO_IMAGEM:-dev}"}
EOF
