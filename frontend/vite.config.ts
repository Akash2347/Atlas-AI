import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined;
          if (id.includes('@xyflow') || id.includes('dagre')) return 'vendor-xyflow';
          if (id.includes('recharts') || id.includes('victory-vendor')) return 'vendor-recharts';
          if (
            id.includes('react-markdown')
            || id.includes('remark-')
            || id.includes('rehype-')
            || id.includes('micromark')
            || id.includes('mdast')
            || id.includes('unist')
            || id.includes('hast')
          ) {
            return 'vendor-markdown';
          }
          if (id.includes('lucide-react')) return 'vendor-icons';
          if (
            id.includes('react-dom')
            || id.includes('/react/')
            || id.includes('\\react\\')
            || id.includes('scheduler')
            || id.includes('clsx')
            || id.includes('tailwind-merge')
          ) {
            return 'vendor-react';
          }
          return undefined;
        },
      },
    },
  },
  server: {
    host: '0.0.0.0',
    port: 5173,
    allowedHosts: ['.trycloudflare.com'],

    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
});
