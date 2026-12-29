<script setup>
// Novidades: o que muda em cada versão do Rowstream (Cloud e instalação própria).
// Fonte única: src/releases.json. Cada release nova ganha uma entrada no topo, nos três idiomas.
import Cabecalho from '../../components/Cabecalho.vue'
import RELEASES from '../../releases.json'
import { VERSAO } from '../../edicao.js'
import { store } from '../../store.js'
import { t as $t, idioma, LOCALE } from '../../i18n.js'

const dia = (d) => new Date(d + 'T12:00').toLocaleDateString(LOCALE, { day: '2-digit', month: 'long', year: 'numeric' })
const texto = (o) => o[idioma] || o.pt
// Compara versões x.y.z pelo número (1.10.0 vem depois de 1.9.0).
const cmp = (a, b) => { const x = a.split('.').map(Number), y = b.split('.').map(Number); for (let i = 0; i < 3; i++) if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) - (y[i] || 0); return 0 }
const atual = (r) => !!VERSAO && (r.ate ? cmp(VERSAO, r.versao) >= 0 && cmp(VERSAO, r.ate) <= 0 : cmp(VERSAO, r.versao) === 0)
</script>

<template>
  <section>
    <Cabecalho :titulo="$t('Novidades')" :subtitulo="$t('O que mudou em cada versão do Rowstream.')" />
    <p class="muted pequeno nota">{{ store.nuvem ? $t('No Rowstream Cloud você usa sempre a versão mais recente.') : $t('Para atualizar a sua instalação: git pull, depois docker compose pull e docker compose up -d.') }}</p>
    <article v-for="r in RELEASES" :key="r.versao" class="cartao cartao-in release">
      <header>
        <h2>v{{ r.versao }}<template v-if="r.ate"> – v{{ r.ate }}</template></h2>
        <span v-if="atual(r)" class="selo ok">{{ $t('Sua versão') }}</span>
        <span class="espaco" />
        <time class="muted pequeno" :datetime="r.data">{{ dia(r.data) }}</time>
      </header>
      <p class="titulo">{{ texto(r.titulo) }}</p>
      <ul><li v-for="(i, n) in texto(r.itens)" :key="n">{{ i }}</li></ul>
    </article>
  </section>
</template>

<style scoped>
.nota { margin: 0 0 16px; }
.release { margin-bottom: 14px; max-width: 860px; }
.release header { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.release h2 { margin: 0; font-size: 20px; }
.espaco { flex: 1; }
.titulo { margin: 6px 0 8px; font-weight: 600; }
.release ul { margin: 0; padding-left: 20px; line-height: 1.6; }
</style>
