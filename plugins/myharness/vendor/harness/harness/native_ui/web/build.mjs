import { build } from "esbuild";
import { readFile, writeFile, mkdir } from "node:fs/promises";
const output = await build({
  entryPoints: [new URL("src/app.js", import.meta.url).pathname],
  bundle: true,
  write: false,
  format: "iife",
  target: "es2022",
  minify: true,
  legalComments: "inline",
});
const css = await readFile(new URL("src/style.css", import.meta.url), "utf8");
const js = output.outputFiles[0].text.replaceAll("</script", "<\\/script");
const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>${css}</style></head><body><main id="review" aria-live="polite"><p>Connecting to Harness…</p></main><script>${js}</script></body></html>`;
await mkdir(new URL("../static/", import.meta.url), { recursive: true });
await writeFile(new URL("../static/review.html", import.meta.url), html);
await writeFile(
  new URL("../static/SDK-LICENSE", import.meta.url),
  await readFile(
    new URL(
      "node_modules/@modelcontextprotocol/ext-apps/LICENSE",
      import.meta.url,
    ),
  ),
);
