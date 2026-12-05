import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { join } from 'node:path'
import { loadEnv } from 'vite'

const root = process.cwd()
const userProfile = process.env.USERPROFILE || process.env.HOME || ''

const pythonCandidates = [
  process.env.AIRE_PYTHON,
  join(root, '.venv', 'Scripts', 'python.exe'),
  userProfile
    ? join(
        userProfile,
        '.cache',
        'codex-runtimes',
        'codex-primary-runtime',
        'dependencies',
        'python',
        'python.exe'
      )
    : null,
  'python',
  'py',
].filter(Boolean)

function resolvePython() {
  const localPython = pythonCandidates.find((candidate) => candidate.includes('\\') && existsSync(candidate))
  return localPython || pythonCandidates.find((candidate) => !candidate.includes('\\')) || 'python'
}

const python = resolvePython()

async function isApiHealthy() {
  try {
    const response = await fetch('http://127.0.0.1:8000/health', {
      signal: AbortSignal.timeout(1500),
    })
    if (!response.ok) {
      return false
    }
    const result = await response.json()
    return result?.status === 'ok'
  } catch {
    return false
  }
}

const existingApiIsHealthy = await isApiHealthy()
const api = existingApiIsHealthy
  ? null
  : spawn(
      python,
      ['-m', 'uvicorn', 'backend.main:app', '--host', '127.0.0.1', '--port', '8000'],
      {
        cwd: root,
        env: { ...process.env, ...loadEnv('development', root, 'VITE_SUPABASE_') },
        stdio: 'inherit',
        shell: false,
      }
    )

if (existingApiIsHealthy) {
  console.log('Forecast API is already running at http://127.0.0.1:8000; reusing it.')
}

const vite = spawn('vite', [], {
  cwd: root,
  stdio: 'inherit',
  shell: true,
})

function stopAll(exitCode = 0) {
  if (api && !api.killed) {
    api.kill()
  }
  if (!vite.killed) {
    vite.kill()
  }
  process.exit(exitCode)
}

if (api) {
  api.on('error', (error) => {
    console.error(`Forecast API failed to start: ${error.message}`)
  })

  api.on('exit', (code) => {
    if (code && code !== 0) {
      console.error(`Forecast API stopped with code ${code}.`)
      stopAll(code)
    }
  })
}

vite.on('error', (error) => {
  console.error(`Vite failed to start: ${error.message}`)
  stopAll(1)
})
vite.on('exit', (code) => {
  stopAll(code || 0)
})

process.on('SIGINT', () => stopAll(0))
process.on('SIGTERM', () => stopAll(0))
