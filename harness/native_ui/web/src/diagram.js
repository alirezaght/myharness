function svg(tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes))
    node.setAttribute(name, String(value));
  if (text != null) node.textContent = text;
  return node;
}

function control(node, item, key, selected, choose) {
  node.setAttribute("role", "button");
  node.setAttribute("tabindex", "0");
  node.setAttribute("data-focus", key);
  const visibleLabel = item.text || item.label;
  const directionalLabel =
    visibleLabel === item.label
      ? visibleLabel
      : `${visibleLabel} · ${item.label}`;
  node.setAttribute("aria-label", `Select ${item.kind} ${directionalLabel}`);
  node.setAttribute("aria-pressed", String(item.id === selected));
  node.addEventListener("click", () => choose(item.id, key));
  node.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      choose(item.id, key);
    }
  });
}

export function renderDiagram(scene, index, selected, choose) {
  const drawing = svg("svg", {
    viewBox: `0 0 ${scene.width} ${scene.height}`,
    width: scene.width,
    height: scene.height,
    role: "group",
    "aria-label": scene.title || scene.type,
  });
  const markerId = `arrow-${index}`;
  const marker = svg("marker", {
    id: markerId,
    viewBox: "0 0 10 10",
    refX: 9,
    refY: 5,
    markerWidth: 8,
    markerHeight: 8,
    orient: "auto",
    markerUnits: "userSpaceOnUse",
  });
  marker.append(
    svg("path", { d: "M 0 0 L 10 5 L 0 10 z", fill: "currentColor" }),
  );
  const definitions = svg("defs", {});
  definitions.append(marker);
  drawing.append(definitions);
  for (const item of scene.items || []) {
    if (item.shape !== "lifeline") continue;
    const center = item.x + item.width / 2;
    drawing.append(
      svg("line", {
        x1: center,
        y1: item.y + item.height,
        x2: center,
        y2: item.bottom,
        stroke: "currentColor",
        "stroke-width": 1,
        "stroke-dasharray": "5 4",
        "aria-hidden": "true",
        "pointer-events": "none",
      }),
    );
  }
  for (const item of scene.items || []) {
    if (item.shape !== "arrow") continue;
    const path = svg("polyline", {
      points: item.points.map((point) => point.join(",")).join(" "),
      "marker-end": `url(#${markerId})`,
      class: item.id === selected ? "selected-edge" : "",
      "data-edge": item.id,
      "aria-hidden": "true",
    });
    path.addEventListener("click", () =>
      choose(item.id, `edge:${index}:${item.id}`),
    );
    drawing.append(path);
  }
  // Accessible edge controls contain only their labels. Their bounds cannot include a
  // reciprocal edge's path and accidentally activate the other direction.
  for (const item of scene.items || []) {
    const node = svg("g", {});
    if (item.shape === "arrow") {
      const position =
        item.text_at || item.points[Math.floor(item.points.length / 2)];
      control(node, item, `edge:${index}:${item.id}`, selected, choose);
      node.append(
        svg(
          "text",
          { x: position[0], y: position[1], class: "edge-label" },
          item.text || item.label,
        ),
      );
    } else if (item.width && item.height) {
      control(node, item, `node:${index}:${item.id}`, selected, choose);
      node.append(
        svg("rect", {
          x: item.x,
          y: item.y,
          width: item.width,
          height: item.height,
          rx: 4,
        }),
        svg("text", { x: item.x + 8, y: item.y + 20 }, item.label),
      );
    } else continue;
    drawing.append(node);
  }
  return drawing;
}
