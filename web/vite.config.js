import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// Descoberta para o rowstream-mcp (agentes de IA): /.well-known/rowstream.json com o endereço da API
// e a chave pública. Só no build do Rowstream Cloud; na instalação própria, o contêiner web escreve
// o arquivo na subida (community/nginx/40-hub-config.sh).
const descoberta = () => ({
  name: 'descoberta-rowstream',
  apply: 'build',
  generateBundle() {
    const supabaseUrl = process.env.VITE_SUPABASE_URL
    const anonKey = process.env.VITE_SUPABASE_ANON_KEY
    if (!supabaseUrl || !anonKey || process.env.VITE_EDICAO === 'propria') return
    const schema = 'rowstream_cloud' // schema-da-nuvem
    this.emitFile({ type: 'asset', fileName: '.well-known/rowstream.json', source: JSON.stringify({ supabaseUrl, anonKey, schema }) })
  },
})

export default defineConfig({ plugins: [vue(), descoberta()] })
