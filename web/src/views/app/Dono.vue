<script setup>
// Dono do produto (só no Rowstream Cloud, para o super admin): visão geral de clientes, uso,
// licenças e cobrança, com atalhos para as telas de administração.
import { computed, onMounted, ref } from 'vue'
import Cabecalho from '../../components/Cabecalho.vue'
import { db, supabase } from '../../supabase.js'
import { store } from '../../store.js'
import { VERSAO } from '../../edicao.js'
import { t as $t, LOCALE } from '../../i18n.js'

const orgs = ref([])
const pessoas = ref(0)
const conexoes = ref(0)
const execs = ref([])
const instalacoes = ref([])
const aberto = ref([])
const erro = ref('')

const check = ({ data, error, count }) => { if (error) throw error; return count ?? data }
async function carregar() {
  try {
    const desde = new Date(Date.now() - 86400000).toISOString()
    const [o, m, c, e, i, f] = await Promise.all([
      db.list('organizacoes', { select: 'id, nome, status, plano_id, criada_em', order: 'criada_em' }),
      supabase.from('membros').select('user_id').then(check),
      supabase.from('conexoes').select('id', { count: 'exact', head: true }).then(check),
      supabase.from('execucoes').select('status').gte('criada_em', desde).then(check),
      db.list('instalacoes', { order: 'ultimo_contato', limit: 1000 }),
      supabase.from('faturas').select('valor, status').in('status', ['aberta', 'vencida']).then(check),
    ])
    orgs.value = o; pessoas.value = new Set(m.map(x => x.user_id)).size; conexoes.value = c
    execs.value = e; instalacoes.value = i; aberto.value = f
  } catch (x) { erro.value = x.message }
}
onMounted(carregar)

const NOMES = { teste: 'Teste grátis', inicial: 'Inicial', essencial: 'Essencial', profissional: 'Premium', empresa: 'Enterprise', community: 'Community' }
const porPlano = computed(() => {
  const m = {}
  for (const o of orgs.value.filter(o => o.status === 'ativa' || o.status === 'teste')) m[o.plano_id] = (m[o.plano_id] || 0) + 1
  return Object.entries(m).sort((a, b) => b[1] - a[1])
})
const emTeste = computed(() => orgs.value.filter(o => o.status === 'teste').length)
const ativas = computed(() => orgs.value.filter(o => o.status === 'ativa').length)
const falhas = computed(() => execs.value.filter(x => x.status === 'falhou').length)
const emUso = computed(() => instalacoes.value.filter(i => (Date.now() - new Date(i.ultimo_contato)) / 86400000 <= 30).length)
const brl = (v) => Number(v).toLocaleString(LOCALE, { style: 'currency', currency: 'BRL' })
const aReceber = computed(() => aberto.value.reduce((s, f) => s + Number(f.valor || 0), 0))
const recentes = computed(() => orgs.value.slice(0, 5))
const nome = computed(() => store.user?.user_metadata?.nome || store.user?.user_metadata?.full_name || store.user?.email)

const ATALHOS = [
  { to: '/app/organizacoes', t: () => $t('Organizações'), d: () => $t('Clientes, plano, situação e faturas') },
  { to: '/app/licencas', t: () => $t('Licenças'), d: () => $t('Instalações próprias e check-in') },
  { to: '/app/auditoria', t: () => $t('Auditoria'), d: () => $t('Quem fez o quê, em todas as organizações') },
  { to: '/app/novidades', t: () => $t('Novidades'), d: () => $t('O que mudou em cada versão') },
]
</script>

<template>
  <section>
    <Cabecalho :titulo="$t('Dono do produto')" :subtitulo="$t('Visão geral do Rowstream: clientes, uso, licenças e cobrança.')" />
    <p v-if="erro" class="alerta">{{ erro }}</p>

    <div class="cartao cartao-in quem">
      <div>
        <p class="muted pequeno">{{ $t('Você entrou como') }}</p>
        <h2>{{ nome }}</h2>
        <p class="selos"><span class="selo info">{{ $t('Super admin') }}</span><span class="selo info">{{ $t('CEO do produto') }}</span></p>
      </div>
      <p class="muted texto">{{ $t('Como dono do Rowstream, você vê todas as organizações, as licenças das instalações próprias e a auditoria, e decide planos e liberações.') }}</p>
      <router-link class="versao" to="/app/novidades"><span class="muted pequeno">{{ $t('Versão em uso') }}</span><b>v{{ VERSAO }}</b></router-link>
    </div>

    <div class="kpis">
      <div class="cartao kpi"><span class="muted pequeno">{{ $t('Organizações ativas') }}</span><b>{{ ativas }}</b><span class="muted pequeno">{{ $t('{n} em teste grátis', { n: emTeste }) }}</span></div>
      <div class="cartao kpi"><span class="muted pequeno">{{ $t('Pessoas') }}</span><b>{{ pessoas }}</b><span class="muted pequeno">{{ $t('com acesso ao Rowstream Cloud') }}</span></div>
      <div class="cartao kpi"><span class="muted pequeno">{{ $t('Conexões') }}</span><b>{{ conexoes }}</b><span class="muted pequeno">{{ $t('em todas as organizações') }}</span></div>
      <div class="cartao kpi"><span class="muted pequeno">{{ $t('Execuções (24 h)') }}</span><b>{{ execs.length }}</b><span class="pequeno" :class="falhas ? 'erro-txt' : 'muted'">{{ $t('{n} com falha', { n: falhas }) }}</span></div>
      <div class="cartao kpi"><span class="muted pequeno">{{ $t('Instalações próprias') }}</span><b>{{ emUso }}</b><span class="muted pequeno">{{ $t('com contato nos últimos 30 dias') }}</span></div>
      <div class="cartao kpi"><span class="muted pequeno">{{ $t('A receber') }}</span><b>{{ brl(aReceber) }}</b><span class="muted pequeno">{{ $t('{n} faturas em aberto', { n: aberto.length }) }}</span></div>
    </div>

    <div class="duas">
      <div class="cartao cartao-in">
        <h3>{{ $t('Clientes por plano') }}</h3>
        <div v-for="[p, n] in porPlano" :key="p" class="barra">
          <span>{{ NOMES[p] || p }}</span>
          <span class="trilho"><span :style="{ width: (n / Math.max(...porPlano.map(x => x[1]))) * 100 + '%' }" /></span>
          <b>{{ n }}</b>
        </div>
        <p v-if="!porPlano.length" class="muted pequeno">{{ $t('Nenhum cliente ainda.') }}</p>
        <h3 class="mt">{{ $t('Últimos clientes') }}</h3>
        <p v-for="o in recentes" :key="o.id" class="linha-org"><span>{{ o.nome }}</span><span class="muted pequeno">{{ NOMES[o.plano_id] || o.plano_id }} · {{ new Date(o.criada_em).toLocaleDateString(LOCALE) }}</span></p>
      </div>
      <div class="atalhos">
        <router-link v-for="a in ATALHOS" :key="a.to" :to="a.to" class="cartao cartao-in atalho"><b>{{ a.t() }}</b><span class="muted pequeno">{{ a.d() }}</span></router-link>
      </div>
    </div>
  </section>
</template>

<style scoped>
.quem { display: grid; grid-template-columns: auto 1fr auto; gap: 24px; align-items: center; margin-bottom: 16px; }
.quem h2 { margin: 2px 0 8px; font-size: 22px; }
.quem p { margin: 0; }
.selos { display: flex; gap: 6px; }
.texto { max-width: 520px; }
.versao { display: flex; flex-direction: column; align-items: flex-end; text-decoration: none; color: inherit; }
.versao b { font-size: 22px; }
.kpis { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-bottom: 16px; }
.kpi { padding: 16px 18px; display: flex; flex-direction: column; gap: 4px; }
.kpi b { font-size: 28px; line-height: 1.1; }
.erro-txt { color: #b0262d; }
.duas { display: grid; grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr); gap: 12px; }
h3 { margin: 0 0 12px; font-size: 15px; }
.mt { margin-top: 20px; }
.barra { display: grid; grid-template-columns: 110px 1fr 32px; gap: 10px; align-items: center; margin-bottom: 8px; font-size: 14px; }
.trilho { height: 8px; background: var(--linha); border-radius: 99px; overflow: hidden; }
.trilho span { display: block; height: 100%; background: var(--primaria); border-radius: 99px; }
.barra b { text-align: right; }
.linha-org { display: flex; justify-content: space-between; gap: 10px; margin: 0 0 8px; font-size: 14px; }
.atalhos { display: grid; gap: 12px; align-content: start; }
.atalho { display: flex; flex-direction: column; gap: 4px; text-decoration: none; color: inherit; }
.atalho:hover { border-color: var(--primaria); }
@media (max-width: 900px) { .quem, .duas { grid-template-columns: 1fr; } .versao { align-items: flex-start; } .kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
</style>
