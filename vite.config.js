import { defineConfig } from 'vite';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.dirname(fileURLToPath(import.meta.url));
export default defineConfig({
  root: path.join(root, 'apps/desktop/renderer'),
  server: {
    host: '127.0.0.1',
    port: 5174,
    strictPort: true,
    proxy: {
      '/view': { target: 'http://127.0.0.1:62702', changeOrigin: false },
      '/health': { target: 'http://127.0.0.1:62702', changeOrigin: false }
    }
  },
  build: { outDir: path.join(root, 'apps/desktop/renderer/dist'), emptyOutDir: true }
});
