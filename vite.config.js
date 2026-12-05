import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import { Buffer } from 'node:buffer'

function requirePublicKey(key) {
  if (!key || key.startsWith('sb_publishable_')) return
  try {
    const segments = key.split('.')
    if (segments.length === 3 &&
        JSON.parse(Buffer.from(segments[1], 'base64url').toString('utf8')).role === 'anon') return
  } catch {
    // Do not include the configured key in errors or logs.
  }
  throw new Error('VITE_SUPABASE_ANON_KEY must be a publishable or legacy anon key.')
}

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), ['VITE_', 'BROWSER'])
  requirePublicKey(env.VITE_SUPABASE_ANON_KEY)

  if (env.BROWSER) {
    process.env.BROWSER = env.BROWSER
  }

  if (env.BROWSER_ARGS) {
    process.env.BROWSER_ARGS = env.BROWSER_ARGS
  }

  return {
    plugins: [react()],
    server: {
      open: true,
      proxy: {
        '/api': {
          target: 'http://127.0.0.1:8000',
          changeOrigin: true,
        },
      },
    },
    preview: {
      open: true,
    },
  }
})
