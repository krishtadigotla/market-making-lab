import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

// Backend: `python3 -m mmlab serve` (stream format v1: GET /api/sessions, WS /api/stream), on 127.0.0.1.
const API = process.env.MMLAB_API ?? 'http://127.0.0.1:8765';

export default defineConfig({
  plugins: [react()],
  server: { host: '127.0.0.1', port: 5173, strictPort: true, proxy: { '/api': { target: API, ws: true } } },
  test: { environment: 'node', include: ['src/**/*.test.ts'] },
});
