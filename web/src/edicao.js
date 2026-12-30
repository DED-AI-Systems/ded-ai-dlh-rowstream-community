// Onde o painel está rodando.
//   Rowstream Cloud (rowstream.com.br): configuração no build (variáveis VITE_* do Netlify).
//   Instalação própria (docker compose, Community ou com licença): o contêiner "web" escreve o
//   /config.js na subida com o endereço e a chave pública da instalação — a mesma imagem serve a todos.
const cfg = (typeof window !== 'undefined' && window.__HUB_CONFIG__) || {}

export const NUVEM = !cfg.propria && import.meta.env.VITE_EDICAO !== 'propria'
export const SUPABASE_URL = cfg.supabaseUrl || import.meta.env.VITE_SUPABASE_URL || 'http://localhost:54321'
export const SUPABASE_ANON_KEY = cfg.anonKey || import.meta.env.VITE_SUPABASE_ANON_KEY || 'anon'
// Verificação anti-robô (Cloudflare Turnstile) só na nuvem.
export const TURNSTILE_SITE_KEY = NUVEM ? (import.meta.env.VITE_TURNSTILE_SITE_KEY || '0x4AAAAAAGxabDPqvWLU_ro0').trim() : ''
export const SITE_PRECOS = 'https://rowstream.com.br/#precos'
// Versão em uso: na instalação própria, a da imagem (vem do /config.js); na nuvem, a última de
// src/releases.json, que o deploy publica junto.
import RELEASES from './releases.json'
// No Cloud, a versão é a da nota mais recente; se a nota cobre um intervalo, vale o fim dele (ate).
export const VERSAO = cfg.versao && cfg.versao !== 'dev' ? cfg.versao : (NUVEM ? (RELEASES[0].ate || RELEASES[0].versao) : '')
