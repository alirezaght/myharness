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

export function renderDiagram(scene, index, selected, choose, namespace = "") {
  const prefix = namespace ? `${namespace}:` : "";
  const drawing = svg("svg", {
    viewBox: `0 0 ${scene.width} ${scene.height}`,
    width: scene.width,
    height: scene.height,
    role: "group",
    "aria-label": scene.title || scene.type,
  });
  const markerId = `${namespace || "design"}-arrow-${index}`;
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
      choose(item.id, `${prefix}edge:${index}:${item.id}`),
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
      control(
        node,
        item,
        `${prefix}edge:${index}:${item.id}`,
        selected,
        choose,
      );
      node.append(
        svg(
          "text",
          { x: position[0], y: position[1], class: "edge-label" },
          item.text || item.label,
        ),
      );
    } else if (item.width && item.height) {
      control(
        node,
        item,
        `${prefix}node:${index}:${item.id}`,
        selected,
        choose,
      );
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

function textNode(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

export function renderChangeIllustration(view, selected, choose) {
  const section = document.createElement("section");
  section.setAttribute("data-change-map", "");
  section.append(textNode("h3", view.caption), textNode("p", view.notice));
  const bindingKey = JSON.stringify([view.binding, view.caption]);
  for (const [index, scene] of (view.scenes || []).entries()) {
    section.append(textNode("h3", scene.title || scene.type));
    const canvas = document.createElement("div");
    canvas.className = "diagram";
    canvas.setAttribute(
      "data-pan",
      `implementation:${bindingKey}:${scene.type}:${index}`,
    );
    const drawing = renderDiagram(
      scene,
      index,
      selected,
      choose,
      "implementation",
    );
    for (const control of drawing.querySelectorAll("[data-focus]")) {
      const id = control
        .getAttribute("data-focus")
        .split(":")
        .slice(3)
        .join(":");
      const part = view.elements?.[id];
      if (part) {
        control.setAttribute("data-change", part.change);
        control.setAttribute("data-inferred", String(part.inferred));
        const provenance = part.inferred
          ? "inferred relationship"
          : "source-backed illustration";
        control.setAttribute(
          "aria-label",
          `${control.getAttribute("aria-label")} · ${part.change} · ${provenance}`,
        );
      }
    }
    canvas.append(drawing);
    section.append(canvas);
  }
  if (view.affected_paths?.length) {
    const affected = document.createElement("details");
    affected.append(textNode("summary", "Affected code areas"));
    const list = document.createElement("ul");
    for (const path of view.affected_paths) list.append(textNode("li", path));
    affected.append(list);
    section.append(affected);
  }
  const detail = document.createElement("div");
  detail.setAttribute("aria-live", "polite");
  detail.setAttribute("data-change-map-detail", "");
  const part = view.elements?.[selected];
  if (part) {
    detail.append(
      textNode(
        "strong",
        `${part.change} · ${part.inferred ? "inferred relationship" : "source-backed illustration"}`,
      ),
      textNode("p", part.explanation),
    );
    for (const reference of part.sources || []) {
      detail.append(
        textNode(
          "p",
          `${reference} · ${view.sources?.[reference] || "Source unavailable"}`,
        ),
      );
    }
  } else {
    detail.append(
      textNode(
        "p",
        selected
          ? "This endpoint is defined by its connected flow."
          : "Select a component or relationship to inspect its approved sources.",
      ),
    );
  }
  section.append(detail);
  return section;
}
