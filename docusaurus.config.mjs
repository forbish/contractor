import { execFileSync } from 'node:child_process';
import { copyFile } from 'node:fs/promises';
import { join } from 'node:path';

export default {
  title: 'Contractor',
  tagline: 'File maintenance with Renovate',
  url: 'https://forbish.github.io',
  baseUrl: '/contractor/',
  staticDirectories: ['assets'],
  favicon: 'contractor.svg',
  trailingSlash: true,
  onBrokenLinks: 'throw',
  onBrokenAnchors: 'throw',
  markdown: {
    format: 'detect',
    hooks: { onBrokenMarkdownLinks: 'throw' },
  },
  plugins: [
    ({ siteDir }) => ({
      name: 'contractor-pages',
      loadContent() {
        return execFileSync(process.platform === 'win32' ? 'python' : 'python3',
          ['tools/build-pages.py'], { cwd: siteDir, encoding: 'utf8' });
      },
      async contentLoaded({ content, actions }) {
        await actions.createData('wizard.json', content);
      },
      async postBuild({ outDir }) {
        await Promise.all([
          copyFile(join(siteDir, 'node_modules/json5/LICENSE.md'), join(outDir, 'json5-LICENSE.md')),
          copyFile(join(siteDir, 'node_modules/js-yaml/LICENSE'), join(outDir, 'yaml-LICENSE.txt')),
        ]);
      },
    }),
  ],
  presets: [
    ['classic', {
      docs: {
        path: 'site/manual',
        routeBasePath: '/',
        sidebarPath: './sidebars.mjs',
      },
      blog: false,
      theme: { customCss: './site/manual.css' },
    }],
  ],
  themeConfig: {
    colorMode: { respectPrefersColorScheme: true },
    navbar: {
      title: 'Contractor',
      logo: { alt: '', src: 'contractor.svg' },
      items: [
        { href: 'https://github.com/forbish/contractor', label: 'GitHub', position: 'right' },
      ],
    },
  },
};
