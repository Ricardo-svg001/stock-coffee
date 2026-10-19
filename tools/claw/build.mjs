// 打包娃娃機模擬器：src/main.js + three + cannon-es → static/claw/claw.<hash>.js
// 用法：cd tools/claw && npm install && npm run build
import { build } from 'esbuild';
import { createHash } from 'crypto';
import fs from 'fs';
import path from 'path';
import zlib from 'zlib';

const out = path.resolve('../../static/claw');
const res = await build({
  entryPoints: ['src/main.js'], bundle: true, minify: true, format: 'iife',
  target: ['es2020', 'chrome90', 'safari15', 'firefox90'], write: false, legalComments: 'none', charset: 'utf8',
});
const code = res.outputFiles[0].contents;
const hash = createHash('sha256').update(code).digest('hex').slice(0, 10);
fs.mkdirSync(out, { recursive: true });
for (const f of fs.readdirSync(out)) if (/^claw\.[0-9a-f]+\.js$/.test(f)) fs.unlinkSync(path.join(out, f));
const name = `claw.${hash}.js`;
fs.writeFileSync(path.join(out, name), code);
const gz = zlib.gzipSync(code, { level: 9 }).length;
console.log(`${name}  ${(code.length / 1024).toFixed(0)} KB（gzip 約 ${(gz / 1024).toFixed(0)} KB）`);
