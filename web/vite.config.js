import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig(({ mode }) => {
  if (mode === 'test') process.env.NODE_ENV = 'test';
  return {
    plugins: [react()],
    test: {
      environment: 'jsdom',
      setupFiles: './src/test/setup.js',
    },
    server: {
      port: 3000,
      proxy: {
        '/api': process.env.VITE_API_PROXY || 'http://localhost:8000',
      },
    },
    build: {
      outDir: 'dist',
    },
  };
});
