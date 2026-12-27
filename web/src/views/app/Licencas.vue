<script setup>
// Licenças (equipe DED AI): instalações próprias que fizeram check-in no Rowstream Cloud.
// Com licença: cliente, plano, versão, último contato e uso. Community: só contagem e versões.
import { computed, onMounted, ref } from 'vue'
import Cabecalho from '../../components/Cabecalho.vue'
import { db, fmt } from '../../supabase.js'
import { t as $t } from '../../i18n.js'

const PLANOS = { essencial: 'Essencial', profissional: 'Premium', empresa: 'Enterprise', community: 'Community' }
const itens = ref([])
const erro = ref('')
const manual = ref('')
const msgManual = ref('')
const verManual = ref(false)

async function carregar() {
  try { itens.value = await db.list('instalacoes', { order: 'ultimo_contato', limit: 1000 }) } catch (e) { erro.value = e.message }
}
onMounted(carregar)

const dias = (v) => (Date.now() - new Date(v).getTime()) / 86400000
function situacao(i) {
  const d = dias(i.ultimo_contato)
  if (i.origem === 'manual') return { cls: 'info', txt: $t('Ativação manual') }
  if (d <= 2) return { cls: 'ok', txt: $t('Em uso') }
  if (d <= 30) return { cls: 'aviso', txt: $t('Sem contato há {n} dias', { n: Math.floor(d) }) }
  return { cls: 'erro', txt: $t('Sem contato há {n} dias', { n: Math.floor(d) }) }
}
const licenciadas = computed(() => itens.value.filter(i => i.licenca_hash))
// A mesma chave em mais de uma instalação ativa nos últimos 7 dias: possível compartilhamento.
const porChave = computed(() => {
  const m = {}
  for (const i of licenciadas.value) if (dias(i.ultimo_contato) <= 7) m[i.licenca_hash] = (m[i.licenca_hash] || 0) + 1
  return m
})
const community = computed(() => {
  const ativas = itens.value.filter(i => !i.licenca_hash && dias(i.ultimo_contato) <= 30)
  const versoes = {}
  for (const i of ativas) versoes[i.versao || '?'] = (versoes[i.versao || '?'] || 0) + 1
  return { ativas: ativas.length, total: itens.value.filter(i => !i.licenca_hash).length,
           versoes: Object.entries(versoes).sort((a, b) => b[1] - a[1]) }
})
const vencida = (i) => i.expira_em && new Date(i.expira_em + 'T23:59:59') < new Date()
// expira_em é só a data (AAAA-MM-DD): mostra como está, sem passar pelo fuso
const dia = (d) => d.split('-').reverse().join('/')

async function registrarManual() {
  msgManual.value = ''
  let corpo
  try { corpo = JSON.parse(manual.value) } catch { msgManual.value = $t('O texto não é um relatório válido. Cole exatamente o que o comando imprimiu.'); return }
  try {
    await db.rpc('registrar_checkin_manual', { p: corpo })
    msgManual.value = $t('Ativação registrada.'); manual.value = ''; verManual.value = false
    await carregar()
  } catch (e) { msgManual.value = e.message }
}
</script>
<template>
  <section>
    <Cabecalho :titulo="$t('Licenças')" :subtitulo="$t('Instalações próprias que avisaram o Rowstream Cloud: ativação, último contato e uso.')">
      <button class="btn" @click="verManual = !verManual">{{ $t('Ativação manual') }}</button>
    </Cabecalho>
    <p v-if="erro" class="alerta">{{ erro }}</p>

    <div v-if="verManual" class="cartao bloco">
      <p class="pequeno muted">{{ $t('Para cliente sem acesso à internet: ele roda o comando abaixo no servidor e envia o resultado.') }}</p>
      <pre class="mono pequeno">docker compose exec worker hub licenca relatorio</pre>
      <textarea v-model="manual" rows="8" class="mono" :placeholder="$t('Cole aqui o relatório (JSON)')" />
      <div class="linha"><button class="btn btn-primario" :disabled="!manual.trim()" @click="registrarManual">{{ $t('Registrar ativação') }}</button>
        <span v-if="msgManual" class="pequeno">{{ msgManual }}</span></div>
    </div>

    <div class="resumo">
      <div class="cartao kpi"><span class="muted pequeno">{{ $t('Licenças em uso') }}</span>
        <b>{{ licenciadas.filter(i => dias(i.ultimo_contato) <= 2).length }}</b><span class="pequeno muted">{{ $t('de {n} instalações com licença', { n: licenciadas.length }) }}</span></div>
      <div class="cartao kpi"><span class="muted pequeno">{{ $t('Community ativas (30 dias)') }}</span>
        <b>{{ community.ativas }}</b><span class="pequeno muted">{{ $t('{n} já registradas', { n: community.total }) }}</span></div>
      <div class="cartao kpi"><span class="muted pequeno">{{ $t('Versões do Community') }}</span>
        <span class="versoes"><span v-for="[v, n] in community.versoes" :key="v" class="selo info">v{{ v }} · {{ n }}</span>
          <span v-if="!community.versoes.length" class="pequeno muted">—</span></span></div>
    </div>

    <div class="cartao">
      <table class="tabela">
        <thead><tr><th>{{ $t('Cliente') }}</th><th>{{ $t('Plano') }}</th><th>{{ $t('Versão') }}</th><th>{{ $t('Ativada em') }}</th>
          <th>{{ $t('Último contato') }}</th><th>{{ $t('Uso') }}</th></tr></thead>
        <tbody>
          <tr v-for="i in licenciadas" :key="i.instancia_id">
            <td><b>{{ i.cliente || '—' }}</b>
              <div v-if="porChave[i.licenca_hash] > 1" class="selo erro">{{ $t('Mesma chave em {n} instalações', { n: porChave[i.licenca_hash] }) }}</div>
              <div class="mono pequeno muted" :title="i.instancia_id">{{ i.instancia_id.slice(0, 8) }}</div></td>
            <td>{{ PLANOS[i.plano] || i.plano }}<div v-if="i.expira_em" class="pequeno" :class="vencida(i) ? 'erro-txt' : 'muted'">{{ vencida(i) ? $t('venceu em {d}', { d: dia(i.expira_em) }) : $t('até {d}', { d: dia(i.expira_em) }) }}</div></td>
            <td class="mono">{{ i.versao || '—' }}</td>
            <td>{{ i.ativada_em ? fmt.data(i.ativada_em) : '—' }}</td>
            <td><span class="selo" :class="situacao(i).cls">{{ situacao(i).txt }}</span><div class="pequeno muted">{{ fmt.relativo(i.ultimo_contato) }}</div></td>
            <td class="pequeno">{{ $t('{o} org. · {u} usuários · {c} conexões', { o: i.contadores.organizacoes ?? '—', u: i.contadores.usuarios ?? '—', c: i.contadores.conexoes ?? '—' }) }}
              <div class="muted">{{ $t('{n} execuções em 24 h', { n: i.contadores.execucoes_24h ?? '—' }) }}</div></td>
          </tr>
        </tbody>
      </table>
      <p v-if="!licenciadas.length" class="vazio">{{ $t('Nenhuma licença ativada ainda.') }}</p>
    </div>
  </section>
</template>
<style scoped>
.resumo { display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; margin-bottom: 16px; }
.kpi { padding: 18px 20px; display: flex; flex-direction: column; gap: 4px; }
.kpi b { font-size: 28px; }
.versoes { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
.bloco { padding: 18px 20px; margin-bottom: 16px; display: flex; flex-direction: column; gap: 10px; }
.bloco textarea { width: 100%; }
.erro-txt { color: #b0262d; }
@media (max-width: 800px) { .resumo { grid-template-columns: 1fr; } }
</style>
