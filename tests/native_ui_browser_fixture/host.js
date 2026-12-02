import { AppBridge, PostMessageTransport } from "../../harness/native_ui/web/node_modules/@modelcontextprotocol/ext-apps/dist/src/app-bridge.js";
const frame = document.getElementById("review-app");
const task = new URLSearchParams(location.search).get("task");
window.__hostEvents = [];
const bridge = new AppBridge(null, { name: "Harness Chromium acceptance host", version: "1.0.0" }, { serverTools: {}, openLinks: {}, logging: {} });
async function call(params) {
  const response = await fetch("/rpc", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(params) });
  if (!response.ok) throw new Error(`MCP host fixture returned ${response.status}`);
  return response.json();
}
bridge.oncalltool = (params) => call(params).catch((error) => { window.__hostEvents.push(`tool error: ${error}`); throw error; });
bridge.oninitialized = async () => {
  window.__hostEvents.push("initialized");
  await bridge.sendToolInput({ arguments: { task } });
  await bridge.sendToolResult(await call({ name: "harness_open", arguments: { task } }));
  window.__hostEvents.push("task opened");
};
bridge.connect(new PostMessageTransport(frame.contentWindow, frame.contentWindow)).then(() => { frame.src = "/resource"; }).catch((error) => { window.__hostEvents.push(`connect error: ${error}`); });
