<script setup>
// Agentes de IA (MCP): gera o código que conecta Claude, ChatGPT, Cursor etc. ao Rowstream.
// O código é o refresh token de uma sessão nova, criada aqui com a senha do usuário (e o anti-robô na
// nuvem) num cliente separado, que não mexe na sessão deste navegador. O rowstream-mcp troca o
// código na primeira vez que se conecta, então ele vale uma vez. "Desconectar agentes" encerra as
// outras sessões da conta (scope: others), inclusive as dos agentes.
import { computed, ref } from 'vue'
import { createClient } from '@supabase/supabase-js'
import Cabecalho from '../../components/Cabecalho.vue'
import Captcha from '../../components/Captcha.vue'
import { supabase, traduzir } from '../../supabase.js'
import { NUVEM, SUPABASE_ANON_KEY, SUPABASE_URL, TURNSTILE_SITE_KEY } from '../../edicao.js'
import { store } from '../../store.js'
import { t as $t } from '../../i18n.js'

const REPO = 'https://github.com/DED-AI-Systems/ded-ai-dlh-mcp-rowstream'
const senha = ref('')
const codigo = ref('')
const erro = ref('')
const aviso = ref('')
const ocupado = ref(false)
const copiado = ref('')
const captcha = ref(null)
const token = ref(null)
const comCaptcha = TURNSTILE_SITE_KEY.length > 0
const endereco = location.origin
const comandoEntrar = computed(() => (NUVEM ? 'rowstream-mcp entrar' : `rowstream-mcp entrar --url ${endereco}`))
const configJson = computed(() => JSON.stringify({ mcpServers: { rowstream: NUVEM ? { command: 'rowstream-mcp' }
  : { command: 'rowstream-mcp', args: ['--url', endereco] } } }, null, 2))
const comandoClaude = computed(() => (NUVEM ? 'claude mcp add rowstream -- rowstream-mcp'
  : `claude mcp add rowstream -- rowstream-mcp --url ${endereco}`))

async function gerar() {
  erro.value = ''; aviso.value = ''; codigo.value = ''
  if (comCaptcha && !token.value) { erro.value = $t('Aguarde a verificação de segurança terminar.'); return }
  ocupado.value = true
  // Cliente à parte, sem guardar nada no navegador: a sessão nova é só do agente.
  const separado = createClient(SUPABASE_URL, SUPABASE_ANON_KEY, {
    auth: { persistSession: false, autoRefreshToken: false, detectSessionInUrl: false, storageKey: 'rowstream-agente' },
  })
  const { data, error } = await separado.auth.signInWithPassword({ email: store.user.email, password: senha.value,
    options: { captchaToken: token.value ?? undefined } })
  ocupado.value = false
  senha.value = ''
  captcha.value?.reset()
  if (error) { erro.value = traduzir(error.message); return }
  codigo.value = data.session.refresh_token
}

async function copiar(texto, qual) {
  try { await navigator.clipboard.writeText(texto); copiado.value = qual; setTimeout(() => (copiado.value = ''), 2000) } catch { /* sem permissão */ }
}

async function desconectar() {
  if (!confirm($t('Desconectar todos os agentes? Isso também encerra a sua sessão em outros navegadores e no app. Esta aba continua conectada.'))) return
  erro.value = ''; aviso.value = ''
  const { error } = await supabase.auth.signOut({ scope: 'others' })
  if (error) erro.value = traduzir(error.message)
  else { codigo.value = ''; aviso.value = $t('Pronto: os agentes e as outras sessões foram desconectados.') }
}
</script>

<template>
  <section>
    <Cabecalho :titulo="$t('Agentes de IA')" :subtitulo="$t('Conecte Claude, ChatGPT, Cursor e outros agentes ao Rowstream pelo protocolo MCP.')" />
    <p v-if="erro" class="alerta">{{ erro }}</p>
    <p v-if="aviso" class="alerta ok">{{ aviso }}</p>

    <div class="grade">
      <article class="cartao passo">
        <h2><span class="num">1</span>{{ $t('Instale o rowstream-mcp') }}</h2>
        <p class="muted">{{ $t('No computador onde o agente roda (precisa de Python 3.11 ou mais novo):') }}</p>
        <div class="cmd"><code>pipx install git+{{ REPO }}</code>
          <button class="btn" @click="copiar('pipx install git+' + REPO, 'instalar')">{{ copiado === 'instalar' ? $t('Copiado') : $t('Copiar') }}</button></div>
        <p class="pequeno muted"><a :href="REPO" target="_blank" rel="noopener">{{ $t('Código e instruções no GitHub') }}</a></p>
      </article>

      <article class="cartao passo">
        <h2><span class="num">2</span>{{ $t('Gere o código de conexão') }}</h2>
        <p class="muted">{{ $t('O agente vai agir com o seu usuário e o seu papel: vê e faz o mesmo que você no painel, nunca as senhas das fontes e destinos.') }}</p>
        <form v-if="!codigo" @submit.prevent="gerar">
          <label class="campo"><span>{{ $t('Confirme a sua senha') }}</span>
            <input v-model="senha" type="password" autocomplete="current-password" required /></label>
          <Captcha ref="captcha" acao="login" @token="token = $event" />
          <button class="btn btn-primario" :disabled="ocupado">{{ ocupado ? $t('Gerando…') : $t('Gerar código de conexão') }}</button>
        </form>
        <template v-else>
          <p class="pequeno"><b>{{ $t('Copie agora: o código aparece só esta vez e vale para uma conexão.') }}</b></p>
          <div class="cmd"><code class="codigo">{{ codigo }}</code>
            <button class="btn" @click="copiar(codigo, 'codigo')">{{ copiado === 'codigo' ? $t('Copiado') : $t('Copiar') }}</button></div>
          <p class="muted pequeno">{{ $t('No terminal, rode o comando abaixo e cole o código quando pedir:') }}</p>
          <div class="cmd"><code>{{ comandoEntrar }}</code>
            <button class="btn" @click="copiar(comandoEntrar, 'entrar')">{{ copiado === 'entrar' ? $t('Copiado') : $t('Copiar') }}</button></div>
          <button class="btn btn-link" @click="codigo = ''">{{ $t('Gerar outro código') }}</button>
        </template>
      </article>

      <article class="cartao passo">
        <h2><span class="num">3</span>{{ $t('Configure o agente') }}</h2>
        <p class="muted">{{ $t('Claude Code:') }}</p>
        <div class="cmd"><code>{{ comandoClaude }}</code>
          <button class="btn" @click="copiar(comandoClaude, 'claude')">{{ copiado === 'claude' ? $t('Copiado') : $t('Copiar') }}</button></div>
        <p class="muted">{{ $t('Claude Desktop, Cursor e outros (arquivo de configuração MCP):') }}</p>
        <div class="cmd bloco"><pre>{{ configJson }}</pre>
          <button class="btn" @click="copiar(configJson, 'json')">{{ copiado === 'json' ? $t('Copiado') : $t('Copiar') }}</button></div>
        <p class="pequeno muted">{{ $t('Peça, por exemplo: "Por que a conexão do ERP falhou hoje?" ou "Roda a conexão de vendas e me avisa quando terminar".') }}</p>
      </article>
    </div>

    <article class="cartao desligar">
      <div>
        <h2>{{ $t('Desconectar agentes') }}</h2>
        <p class="muted">{{ $t('Corta o acesso de todos os agentes conectados à sua conta. Também encerra a sua sessão em outros navegadores e no app; esta aba continua conectada.') }}</p>
      </div>
      <button class="btn" @click="desconectar">{{ $t('Desconectar agentes') }}</button>
    </article>
  </section>
</template>

<style scoped>
.grade { display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; align-items: start; }
.passo { padding: 20px; display: flex; flex-direction: column; gap: 10px; }
.passo h2, .desligar h2 { font-size: 17px; display: flex; align-items: center; gap: 10px; margin: 0; }
.num { display: inline-grid; place-items: center; width: 26px; height: 26px; border-radius: 50%; background: var(--primaria); color: #fff; font-size: 14px; }
.cmd { display: flex; gap: 10px; align-items: center; background: var(--menu); border-radius: 10px; padding: 10px 10px 10px 14px; }
.cmd code, .cmd pre { color: #d8d8f0; font-size: 12.5px; flex: 1; word-break: break-all; font-family: 'IBM Plex Mono', monospace; margin: 0; white-space: pre-wrap; }
.cmd.bloco { align-items: flex-start; }
.cmd .btn { background: rgba(255,255,255,.12); color: #fff; border-color: transparent; flex: none; }
.codigo { letter-spacing: .02em; }
.desligar { margin-top: 16px; padding: 20px; display: flex; gap: 20px; align-items: center; justify-content: space-between; }
@media (max-width: 1100px) { .grade { grid-template-columns: 1fr; } .desligar { flex-direction: column; align-items: flex-start; } }
</style>
