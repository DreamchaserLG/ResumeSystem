import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'
import release from './release-version.json'

export default defineConfig({
  plugins: [
    vue(),
    {
      name: 'release-revision',
      apply: 'build',
      generateBundle() {
        const revision = process.env.RESUME_RELEASE_REVISION || release.revision
        this.emitFile({ type:'asset', fileName:'release.json', source:JSON.stringify({...release,revision}) })
      },
    },
  ],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    port: 5173,
    host: true,
    proxy: {
      '/api': {
        // 宿主开发默认 8001；compose 容器内通过 API_PROXY_TARGET=http://api:8000 覆盖
        target: process.env.API_PROXY_TARGET ?? 'http://localhost:8001',
        changeOrigin: true,
      },
    },
  },
})
