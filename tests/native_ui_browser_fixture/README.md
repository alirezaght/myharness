# Native UI browser host fixture

`host.js` is bundled as `host.bundle.js` from the exact pinned `@modelcontextprotocol/ext-apps` SDK source in `harness/native_ui/web/package-lock.json`. The checked-in bundle lets the Chromium evidence run from a clean Python-only checkout; it does not depend on `node_modules` at test time. Regenerate after changing the fixture or lockfile:

```sh
npm ci --ignore-scripts --prefix harness/native_ui/web
node --input-type=module -e 'import {build} from "./harness/native_ui/web/node_modules/esbuild/lib/main.js"; await build({entryPoints:["tests/native_ui_browser_fixture/host.js"], bundle:true, format:"esm", platform:"browser", outfile:"tests/native_ui_browser_fixture/host.bundle.js", legalComments:"inline"})'
```

The host uses the SDK's `AppBridge` and `PostMessageTransport`; the foreground Harness process and its MCP resource/tool handlers remain real. Only the external desktop surface and final paid execution-provider launch are fixture seams.
