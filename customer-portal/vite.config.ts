import { defineConfig } from 'vite'; import react from '@vitejs/plugin-react';
export default defineConfig({plugins:[react()],resolve:{dedupe:['react']},server:{fs:{allow:['.','../portal-shared']},port:5174,strictPort:true,proxy:{'/api':process.env.BANK_API_URL || 'http://127.0.0.1:8000'}}});
