// The kit reaches a Kiro Crew only through the published client, and depends on
// nothing but React: every import in src/ is relative, react, or @aws/kiro-crew.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, it } from 'vitest';

const SRC = join(import.meta.dirname, '..', 'src');
const ALLOWED = /^(\.\/[^/]+\.js|react|@aws\/kiro-crew)$/;

it('imports only react, @aws/kiro-crew and its own modules', () => {
  const files = readdirSync(SRC).filter((f) => /\.tsx?$/.test(f));
  expect(files.length).toBeGreaterThan(0);
  const found: string[] = [];
  for (const file of files) {
    // Usage examples in comments are not imports.
    const code = readFileSync(join(SRC, file), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
    for (const m of code.matchAll(/(?:from|import)\s*['"]([^'"]+)['"]/g)) {
      found.push(`${file}: ${m[1]}`);
    }
  }
  expect(found.length).toBeGreaterThan(0);
  expect(found.filter((f) => !ALLOWED.test(f.split(': ')[1]!))).toEqual([]);
});
it('keeps explicit shadow-host themes after the system dark-mode block', () => {
  const css = readFileSync(join(SRC, 'styles.css'), 'utf8');
  const mediaStart = css.indexOf('@media (prefers-color-scheme: dark)');
  expect(mediaStart).toBeGreaterThanOrEqual(0);
  const mediaEnd = css.indexOf('\n}', mediaStart);
  expect(mediaEnd).toBeGreaterThan(mediaStart);
  for (const theme of ['dark', 'light']) {
    expect(css.indexOf(`:host([data-kcui-theme='${theme}'])`)).toBeGreaterThan(mediaEnd);
  }
});
