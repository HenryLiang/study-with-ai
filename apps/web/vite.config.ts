import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

const proxyTarget = process.env.SWA_API_PROXY_TARGET || 'http://127.0.0.1:8000';

const v1Proxy = {
  '/v1': {
    target: proxyTarget,
    changeOrigin: false,
  },
};

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: false,
    proxy: v1Proxy,
  },
  preview: {
    host: '127.0.0.1',
    port: 4173,
    proxy: v1Proxy,
  },
});
