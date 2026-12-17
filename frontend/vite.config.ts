import { defineConfig, loadEnv, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'path'

// Public pages that go into sitemap.xml (the app screens and the guest links
// /respond and /scan are left out on purpose).
const PUBLIC_PATHS = ['/', '/features', '/pricing', '/about', '/faq', '/contact', '/terms', '/privacy', '/refunds']

// Writes robots.txt and sitemap.xml and fills %SITE_ORIGIN% in index.html from
// VITE_SITE_ORIGIN (default https://lavernaevents.com), so a domain change is
// one environment variable and no file edits.
function seoFiles(origin: string): Plugin {
  return {
    name: 'laverna-seo-files',
    transformIndexHtml: (html) => html.replaceAll('%SITE_ORIGIN%', origin),
    generateBundle() {
      this.emitFile({
        type: 'asset',
        fileName: 'robots.txt',
        source: [
          'User-agent: *',
          'Allow: /',
          'Disallow: /portal',
          'Disallow: /admin',
          'Disallow: /photographer',
          'Disallow: /payment',
          '',
          `Sitemap: ${origin}/sitemap.xml`,
          '',
        ].join('\n'),
      })
      this.emitFile({
        type: 'asset',
        fileName: 'sitemap.xml',
        source:
          '<?xml version="1.0" encoding="UTF-8"?>\n' +
          '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' +
          PUBLIC_PATHS.map((p) => `  <url><loc>${origin}${p === '/' ? '/' : p}</loc></url>`).join('\n') +
          '\n</urlset>\n',
      })
    },
  }
}

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'VITE_')
  const origin = (env.VITE_SITE_ORIGIN?.trim() || 'https://lavernaevents.com').replace(/\/+$/, '')

  return {
    plugins: [react(), tailwindcss(), seoFiles(origin)],
    resolve: {
      alias: {
        "@": path.resolve(__dirname, "./src"),
      },
    },
  }
})
