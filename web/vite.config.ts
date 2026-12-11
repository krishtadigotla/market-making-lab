import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

// The sessions API (server/sessions_server.py) is read-only and binds 127.0.0.1.
const API = process.env.MMLAB_API ?? 'http://127.0.0.1:8765';

export default defineConfig({
  plugins: [react()],
  server: { host: '127.0.0.1', port: 5173, strictPort: true, proxy: { '/api': API } },
  test: { environment: 'node', include: ['src/**/*.test.ts'] },
});
