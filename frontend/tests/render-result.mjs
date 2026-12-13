// Render the real table component from a backend-produced result on stdin.
import { build } from 'esbuild';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { readFileSync, existsSync } from 'node:fs';
import path from 'node:path';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

let input = '';
for await (const chunk of process.stdin) input += chunk;
const bundle = await build({
  entryPoints: [fileURLToPath(new URL('../src/components/ResultView.tsx', import.meta.url))],
  bundle: true, write: false, platform: 'node', format: 'cjs', packages: 'external', jsx: 'automatic', tsconfigRaw: {},
  plugins: [{ name: 'local-source', setup(builder) {
    builder.onResolve({ filter: /.*/ }, args => {
      if (args.kind !== 'entry-point' && !args.path.startsWith('.')) return { path: args.path, external: true };
      const base = path.resolve(args.importer ? path.dirname(args.importer) : process.cwd(), args.path);
      const resolved = [base, base + '.ts', base + '.tsx'].find(candidate => existsSync(candidate));
      if (!resolved) throw new Error('Missing source: ' + base);
      return { path: resolved, namespace: 'source' };
    });
    builder.onLoad({ filter: /.*/, namespace: 'source' }, args => ({
      contents: readFileSync(args.path, 'utf8'), loader: args.path.endsWith('.tsx') ? 'tsx' : 'ts',
    }));
  } }],
});
const module = { exports: {} };
new Function('require', 'module', 'exports', bundle.outputFiles[0].text)(
  createRequire(import.meta.url), module, module.exports);
process.stdout.write(renderToStaticMarkup(React.createElement(module.exports.default, { result: JSON.parse(input) })));
