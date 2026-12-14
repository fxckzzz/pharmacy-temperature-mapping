/* Экран «Схема»: план аптеки фоном, поверх — значки, рисунок «как в Paint» и точки логгеров.
   Всё нарисованное — отдельные объекты (Fabric.js): их можно двигать, растягивать, поворачивать, стирать.
   Сохраняется само: рисунок (JSON), картинка без точек логгеров (base.png) и где стоят точки.
   Точки сервер дорисовывает сам при сборке — геометрия подписи такая же, как в kartirovanie/scheme.py. */
(function () {
  "use strict";
  const D = JSON.parse(document.getElementById("scheme-data").textContent);
  const G = D.geom;
  const FONT = '"Times New Roman", Times, "Liberation Serif", serif';
  const [W, H] = D.size;
  const wrap = document.getElementById("wrap");
  const cv = new fabric.Canvas("cv", {
    preserveObjectStacking: true, selection: false, backgroundColor: "#fff",
    targetFindTolerance: 6, perPixelTargetFind: false,
  });
  fabric.Object.prototype.set({
    cornerSize: 12, touchCornerSize: 34, transparentCorners: false, cornerColor: "#1e63d6",
    cornerStrokeColor: "#fff", borderColor: "#1e63d6", cornerStyle: "circle", padding: 4,
  });

  const catalog = Object.fromEntries(D.catalog.map((c) => [c.type, c]));
  const order = D.catalog.map((c) => c.type);
  const points = Object.fromEntries(D.points.map((p) => [p.ref, p]));
  const fridges = Object.fromEntries(D.fridges.map((f) => [f.id, f]));
  const markers = new Map();               // ref → объект точки на схеме
  let mode = "move", thick = 2, fit = 1, bg = null, loading = false;
  const WALL = 12;                         // толщина стены на схеме (у коллег ~11 px на плане 1185 px)

  const $ = (id) => document.getElementById(id);
  const lg = { box: $("lg"), form: $("lg-form"), err: $("lg-err"), ok: $("lg-ok"), at: null, busy: false, last: "" };
  const kind = (o) => (o && o.data && o.data.kind) || "";
  const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);

  function setStatus(text, cls) {
    const s = $("save-status");
    if (s) { s.textContent = text; s.className = "save-status " + (cls || ""); }
  }

  // ---------- размер и масштаб ----------

  function layout() {
    const w = wrap.clientWidth;
    fit = w / W;
    cv.setDimensions({ width: w, height: Math.round(H * fit) });
    cv.setViewportTransform([fit, 0, 0, fit, 0, 0]);
  }

  function zoomTo(z, pt) {
    z = Math.max(fit * 0.5, Math.min(fit * 8, z));
    cv.zoomToPoint(pt || new fabric.Point(cv.getWidth() / 2, cv.getHeight() / 2), z);
  }

  function viewCenter() {
    const inv = fabric.util.invertTransform(cv.viewportTransform);
    return fabric.util.transformPoint(new fabric.Point(cv.getWidth() / 2, cv.getHeight() / 2), inv);
  }

  // ---------- значки ----------

  const text = (s, size, extra) => new fabric.Text(String(s), Object.assign({
    fontFamily: FONT, fontWeight: "bold", fontSize: size, fill: "#000", originX: "center", originY: "center",
  }, extra || {}));

  function frame(w, h, fill) {
    return new fabric.Rect({
      width: w, height: h, fill: fill || "#fff", stroke: "#000", strokeWidth: 2,
      originX: "center", originY: "center", strokeUniform: true,
    });
  }

  // предмет из «Обозначений»: прямоугольник с номером, полоса (радиатор) или просто номер (дверь, окно)
  function makeItem(data, w, h) {
    const shape = (catalog[data.type] || {}).shape || "box";
    const num = text("?", 26, { data: { role: "num" } });
    let parts;
    if (shape === "box") parts = [frame(w || 80, h || 50), num];
    else if (shape === "bar") {
      parts = [new fabric.Rect({ width: w || 90, height: 8, fill: "#000", originX: "center", originY: "center" }), num];
      num.set({ top: -22 });
    } else parts = [num];
    return new fabric.Group(parts, { data: Object.assign({}, data, { kind: "item" }) });
  }

  function makeTag(label, w, h) {             // рамка с надписью («стол», «касса») — без номера
    const t = text(label || "стол", 18, { data: { role: "label" } });
    const ww = Math.max(w || 0, t.width + 16), hh = Math.max(h || 0, 34);
    return new fabric.Group([frame(ww, hh), t], { data: { kind: "tag", text: label || "стол" } });
  }

  function makeAC(w) {                         // кондиционер настенный — как значок в шаблоне
    const ww = w || 74;
    const parts = [frame(ww, 18)];
    for (const y of [-4, 0, 4]) {
      parts.push(new fabric.Rect({ width: ww - 14, height: 1.5, fill: "#000", top: y, originX: "center", originY: "center" }));
    }
    return new fabric.Group(parts, { data: { kind: "ac" } });
  }

  function makeRoman(room) {
    return text(room.numeral, 46, { data: { kind: "roman", numeral: room.numeral, room_id: room.id } });
  }

  // точка логгера: чёрная точка + подпись сбоку (как в scheme.py)
  function measure(s, size) {
    return s ? new fabric.Text(s, { fontFamily: FONT, fontWeight: "bold", fontSize: size }).width : 0;
  }

  function makeMarker(ref, side) {
    const p = points[ref];
    const wm = measure(p.main, G.MAIN);
    const tw = wm + (p.sub ? measure(p.sub, G.SUB) + 1 : 0);
    const bw = tw + (p.oval ? 2 * G.PAD_X : 0), bh = G.MAIN + (p.oval ? 2 * G.PAD_Y : 0);
    const d = G.DOT_R + G.GAP;
    const [cx, cy] = { l: [-d - bw / 2, 0], t: [0, -d - bh / 2], b: [0, d + bh / 2] }[side] || [d + bw / 2, 0];
    const parts = [];
    if (p.oval) {
      parts.push(new fabric.Ellipse({ left: cx, top: cy, rx: bw / 2, ry: bh / 2, originX: "center", originY: "center",
        fill: "#fff", stroke: "#000", strokeWidth: G.LINE }));
    }
    const tx = cx - tw / 2;
    parts.push(text(p.main, G.MAIN, { left: tx, top: cy, originX: "left" }));
    if (p.sub) parts.push(text(p.sub, G.SUB, { left: tx + wm + 1, top: cy + G.SUB * 0.38, originX: "left" }));
    parts.push(new fabric.Circle({ left: 0, top: 0, radius: G.DOT_R, fill: "#000", originX: "center", originY: "center",
      data: { role: "dot" } }));
    const g = new fabric.Group(parts, { data: { kind: "marker", ref, side: side || "r" } });
    g.__dot = parts[parts.length - 1];
    g.__label = labelKey(p);
    return g;
  }

  const labelKey = (p) => `${p.main}|${p.sub}|${p.oval}`;

  function dotPos(g) {
    const c = g.getCenterPoint();
    return { x: c.x + g.__dot.left, y: c.y + g.__dot.top };
  }

  function putDot(g, x, y) {
    g.setPositionByOrigin(new fabric.Point(x - g.__dot.left, y - g.__dot.top), "center", "center");
    g.setCoords();
  }

  function addMarker(ref, x, y, side) {
    const g = makeMarker(ref, side);
    putDot(g, x, y);
    prepare(g);
    cv.add(g);
    markers.set(ref, g);
    return g;
  }

  // какие ручки показывать: точку только двигать, номер — двигать и поворачивать
  function prepare(o) {
    const k = kind(o);
    const none = { tl: false, tr: false, bl: false, br: false, ml: false, mr: false, mt: false, mb: false };
    if (k === "marker") o.set({ hasControls: false, lockScalingX: true, lockScalingY: true, lockRotation: true });
    else if (k === "roman" || (k === "item" && (catalog[o.data.type] || {}).shape === "mark")) {
      o.set({ lockScalingX: true, lockScalingY: true });
      o.setControlsVisibility(none);
    } else if ((k === "item" && (catalog[o.data.type] || {}).shape === "bar") || k === "ac") {
      o.set({ lockScalingY: true });
      o.setControlsVisibility(Object.assign({}, none, { ml: true, mr: true }));
    }
    if (k === "item") {
      const n = o._objects.find((x) => x.data && x.data.role === "num");
      if (n) o.__num = n;
    }
    if (k === "marker" && !o.__dot) o.__dot = o._objects[o._objects.length - 1];
    if (k === "room") o.perPixelTargetFind = true;   // хватается за стену, а внутри — пусто (можно двигать план)
    o.selectable = mode === "move";
  }

  function replace(old, obj) {
    const i = cv.getObjects().indexOf(old);
    obj.set({ angle: old.angle });
    obj.setPositionByOrigin(old.getCenterPoint(), "center", "center");
    prepare(obj);
    cv.remove(old);
    cv.insertAt(obj, i);
    obj.setCoords();
    cv.setActiveObject(obj);
  }

  // растянули значок — пересобираем, чтобы номер и рамка не искажались
  function rebuild(o) {
    const base = o._objects[0];
    const w = base.width * o.scaleX, h = base.height * o.scaleY;
    const k = kind(o);
    replace(o, k === "item" ? makeItem(o.data, w, h) : k === "tag" ? makeTag(o.data.text, w, h) : makeAC(w));
  }

  function add(obj) {
    obj.setPositionByOrigin(viewCenter(), "center", "center");
    prepare(obj);
    cv.add(obj);
    obj.setCoords();
    setMode("move");
    cv.setActiveObject(obj);
    changed();
  }

  function removeObj(o) {
    if (kind(o) === "marker") markers.delete(o.data.ref);
    cv.remove(o);
    cv.discardActiveObject();
    changed();
  }

  // ---------- «Обозначения» и номера на значках ----------

  function legendEntries() {
    const items = cv.getObjects().filter((o) => kind(o) === "item");
    const byKey = new Map();
    for (const o of items) {
      const t = o.data.type;
      let key = t, label = (catalog[t] || {}).text || t, sub = 0, ref = null;
      if (t === "fridge") {
        const f = fridges[o.data.ref];
        key = "fridge:" + o.data.ref; ref = o.data.ref;
        label = f ? f.text : "холодильник"; sub = f ? f.number : 99;
      } else if (t === "custom") {
        label = (o.data.text || "").trim() || "свой предмет";
        key = "custom:" + label.toLowerCase();
      }
      if (!byKey.has(key)) byKey.set(key, { type: t, ref, text: label, sort: [order.indexOf(t), sub, label] });
      o.__key = key;
    }
    const list = [...byKey.values()].sort((a, b) =>
      a.sort[0] - b.sort[0] || a.sort[1] - b.sort[1] || a.sort[2].localeCompare(b.sort[2]));
    list.forEach((e, i) => { e.num = i + 1; });
    for (const o of items) {
      const n = String(byKey.get(o.__key).num);
      if (o.__num && o.__num.text !== n) { o.__num.set("text", n); o.dirty = true; }
    }
    return list;
  }

  function romans() {
    const seen = new Map();
    for (const o of cv.getObjects()) {
      if (kind(o) === "roman" && !seen.has(o.data.numeral)) seen.set(o.data.numeral, o.data.room_id);
    }
    return [...seen.entries()].map(([numeral, room_id]) => ({ numeral, room_id }));
  }

  function hasAC() { return cv.getObjects().some((o) => kind(o) === "ac"); }

  function renderLegend(list) {
    const ul = $("legend");
    ul.innerHTML = "";
    const li = (s) => { const x = document.createElement("li"); x.textContent = s; ul.appendChild(x); };
    list.forEach((e) => li(`${e.num} – ${e.text}`));
    if (hasAC()) li("▭ кондиционер (настенный)");
    const rooms = Object.fromEntries(D.rooms.map((r) => [r.id, r.name]));
    romans().forEach((r) => li(`${r.numeral} – ${(rooms[r.room_id] || "").toLowerCase()}`));
    if (!ul.children.length) li("Пока пусто: добавьте значки.");
  }

  // ---------- точки логгеров (список) ----------

  function renderTray() {
    const ul = $("tray");
    ul.innerHTML = "";
    if (!D.points.length) {
      ul.innerHTML = '<li class="hint">Точек пока нет. Нажмите «＋ Логгер», потом место на плане.</li>';
      return;
    }
    let where = null;
    for (const p of D.points) {
      if (p.where !== where) {
        where = p.where;
        const h = document.createElement("li");
        h.className = "tray-h"; h.textContent = where;
        ul.appendChild(h);
      }
      const li = document.createElement("li");
      const on = markers.has(p.ref);
      const name = document.createElement("button");
      name.type = "button";
      name.className = "tool tray-pt" + (on ? " on" : "");
      name.innerHTML = `<b></b> <span></span>`;
      name.querySelector("b").textContent = p.main + (p.sub ? " " + p.sub : "");
      name.querySelector("span").textContent = on ? "на схеме ✓" : "поставить";
      name.onclick = () => {
        if (markers.has(p.ref)) { setMode("move"); cv.setActiveObject(markers.get(p.ref)); cv.requestRenderAll(); renderSel(); return; }
        const c = viewCenter();
        const g = addMarker(p.ref, c.x, c.y, "r");
        setMode("move");
        cv.setActiveObject(g);
        changed();
      };
      const star = document.createElement("button");
      star.type = "button";
      star.className = "tool star" + (p.star ? " on" : "");
      star.textContent = p.star ? "★" : "☆";
      star.title = p.star ? "Рекомендованная точка для отчёта" : "Сделать рекомендованной для отчёта";
      star.setAttribute("aria-label", star.title);
      star.onclick = () => toggleStar(p);
      li.append(name, star);
      ul.appendChild(li);
    }
  }

  async function toggleStar(p) {
    const value = p.star ? "0" : "1";
    try {
      const r = await fetch(`/api/${p.api}/${p.id}`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ field: "recommended", value }),
      });
      const d = await r.json();
      if (!r.ok || !d.ok) throw new Error(d.error || "Не сохранилось");
      for (const q of D.points) if (q.where === p.where && q !== p) q.star = false;
      p.star = value === "1";
      setStatus("Сохранено", "ok");
    } catch (e) {
      setStatus("Не сохранено: " + e.message, "err");
    }
    renderTray();
    renderSel();
  }

  // ---------- выбранный значок ----------

  function btn(label, fn, cls) {
    const b = document.createElement("button");
    b.type = "button"; b.className = "btn " + (cls || ""); b.textContent = label; b.onclick = fn;
    return b;
  }

  function renderSel() {
    const box = $("sel");
    const o = cv.getActiveObject();
    box.innerHTML = "";
    if (!o || mode !== "move") { box.hidden = true; return; }
    box.hidden = false;
    const k = kind(o);
    const h = document.createElement("h3");
    const row = document.createElement("div");
    row.className = "sel-row";
    const rotate = btn("Повернуть 90°", () => { o.rotate(((o.angle || 0) + 90) % 360); o.setCoords(); cv.requestRenderAll(); changed(); });
    const del = btn("Удалить", () => removeObj(o), "danger");
    if (k === "marker") {
      const p = points[o.data.ref];
      h.textContent = `Точка ${p.main}${p.sub ? " " + p.sub : ""} · ${p.where}`;
      const sides = ["r", "b", "l", "t"], names = { r: "справа", b: "снизу", l: "слева", t: "сверху" };
      row.append(
        btn(`Подпись ${names[o.data.side] || "справа"} ↻`, () => {
          const at = dotPos(o);
          const next = sides[(sides.indexOf(o.data.side) + 1) % 4];
          const g = makeMarker(o.data.ref, next);
          const i = cv.getObjects().indexOf(o);
          cv.remove(o);
          putDot(g, at.x, at.y);
          prepare(g);
          cv.insertAt(g, i);
          markers.set(o.data.ref, g);
          cv.setActiveObject(g);
          changed();
        }),
        btn(p.star ? "★ Рекомендованная" : "☆ Рекомендую для отчёта", () => toggleStar(p), p.star ? "primary" : ""),
        btn("Убрать со схемы", () => removeObj(o), "danger"));
    } else if (k === "item") {
      const e = legendEntries().find((x) => x.type === o.data.type && (x.type !== "fridge" || x.ref === o.data.ref) &&
        (x.type !== "custom" || x.text === ((o.data.text || "").trim() || "свой предмет")));
      h.textContent = e ? `${e.num} – ${e.text}` : "Значок";
      if (o.data.type === "custom") {
        box.append(h, field("Название в «Обозначениях»", o.data.text || "", (v) => { o.data.text = v; changed(); }));
        row.append(rotate, del);
        box.append(row);
        return;
      }
      row.append(rotate, del);
    } else if (k === "tag") {
      h.textContent = "Надпись в рамке (в «Обозначения» не идёт)";
      box.append(h, field("Надпись", o.data.text || "", (v) => {
        const n = makeTag(v, o._objects[0].width * o.scaleX, o._objects[0].height * o.scaleY);
        replace(o, n); changed();
      }));
      row.append(rotate, del);
      box.append(row);
      return;
    } else if (k === "roman") {
      const r = D.rooms.find((x) => x.id === o.data.room_id);
      h.textContent = `${o.data.numeral} – ${r ? r.name : "помещение"}`;
      row.append(del);
    } else if (k === "ac") {
      h.textContent = "Кондиционер (настенный)";
      row.append(rotate, del);
    } else if (k === "room") {
      h.textContent = "Комната — тяните за углы, чтобы изменить размер";
      row.append(del);
    } else {
      h.textContent = o.type === "i-text" ? "Текст (нажмите дважды, чтобы исправить)" : "Рисунок";
      row.append(rotate, del);
    }
    box.append(h, row);
  }

  function field(label, value, onChange) {
    const l = document.createElement("label");
    l.className = "f";
    l.innerHTML = '<span class="lbl"></span><input type="text" autocomplete="off">';
    l.querySelector(".lbl").textContent = label;
    const i = l.querySelector("input");
    i.value = value;
    i.addEventListener("change", () => onChange(i.value.trim()));
    return l;
  }

  // ---------- палитра ----------

  function renderPalette() {
    const pal = $("palette");
    pal.innerHTML = "";
    const b = (label, fn, title) => {
      const x = document.createElement("button");
      x.type = "button"; x.className = "tool"; x.textContent = label; x.onclick = fn;
      if (title) x.title = title;
      pal.appendChild(x);
    };
    for (const c of D.catalog) {
      if (c.type === "fridge" || c.type === "custom") continue;
      b(cap(c.text), () => add(makeItem({ type: c.type })));
    }
    for (const f of D.fridges) b(`Холодильник №${f.number}`, () => add(makeItem({ type: "fridge", ref: f.id })), f.text);
    b("Свой предмет…", () => { add(makeItem({ type: "custom", text: "" })); const i = $("sel").querySelector("input"); if (i) i.focus(); },
      "Предмет с номером и своим названием в «Обозначениях»");
    b("Кондиционер", () => add(makeAC()));
    b("Надпись в рамке", () => add(makeTag("стол")), "Стол, касса, тумба — без номера");
    for (const r of D.rooms) b(`${r.numeral} – ${r.name}`, () => add(makeRoman(r)), "Римская цифра помещения");
  }

  // ---------- режимы рисования ----------

  function setMode(m) {
    mode = m;
    cv.isDrawingMode = m === "pencil";
    if (cv.isDrawingMode) {
      cv.freeDrawingBrush = new fabric.PencilBrush(cv);
      cv.freeDrawingBrush.width = thick;
      cv.freeDrawingBrush.color = "#000";
    }
    cv.skipTargetFind = ["logger", "line", "room", "rect", "white", "text", "pencil"].includes(m);
    cv.getObjects().forEach((o) => { o.selectable = m === "move"; });
    if (m !== "move") cv.discardActiveObject();
    cv.defaultCursor = m === "move" ? "grab" : m === "erase" ? "not-allowed" : "crosshair";
    if (m !== "logger") closeLogger();
    document.querySelectorAll("[data-mode]").forEach((x) => x.setAttribute("aria-pressed", String(x.dataset.mode === m)));
    cv.requestRenderAll();
    renderSel();
  }

  let draft = null, start = null, pan = null, pinch = null, tap = null;

  function client(e) {
    const t = (e.touches && e.touches[0]) || (e.changedTouches && e.changedTouches[0]) || e;
    return { x: t.clientX, y: t.clientY };
  }

  cv.on("mouse:down", (opt) => {
    if (pinch) return;
    const p = cv.getPointer(opt.e);
    if (mode === "logger") {                    // нажатие — окошко «Логгер»; если тянут — двигаем план
      tap = { p, c: client(opt.e) };
      pan = client(opt.e);
      return;
    }
    if (mode === "move") {
      if (!opt.target) { pan = client(opt.e); cv.setCursor("grabbing"); }
      return;
    }
    if (mode === "erase") { if (opt.target) removeObj(opt.target); return; }
    if (mode === "text") {
      const t = new fabric.IText("Текст", { left: p.x, top: p.y, fontFamily: FONT, fontWeight: "bold", fontSize: 24,
        fill: "#000", data: { kind: "paint" } });
      cv.add(t);
      setMode("move");
      cv.setActiveObject(t);
      t.enterEditing();
      t.selectAll();
      changed();
      return;
    }
    start = p;
    if (mode === "line") {
      draft = new fabric.Line([p.x, p.y, p.x, p.y], { stroke: "#000", strokeWidth: thick, strokeLineCap: "round",
        data: { kind: "paint" } });
    } else if (mode === "room") {                // стены комнаты — толщиной как у коллег, внутри пусто
      draft = new fabric.Rect({ left: p.x, top: p.y, width: 1, height: 1, fill: "", stroke: "#000",
        strokeWidth: WALL, strokeUniform: true, strokeLineJoin: "miter", data: { kind: "room" } });
    } else if (mode === "rect" || mode === "white") {
      draft = new fabric.Rect({ left: p.x, top: p.y, width: 1, height: 1,
        fill: mode === "white" ? "#fff" : "", stroke: mode === "white" ? "" : "#000",
        strokeWidth: mode === "white" ? 0 : thick, strokeUniform: true,
        data: { kind: "paint", white: mode === "white" } });
    }
    if (draft) { draft.selectable = false; cv.add(draft); }
  });

  cv.on("mouse:move", (opt) => {
    if (pinch) return;
    if (pan) {
      const c = client(opt.e);
      cv.relativePan(new fabric.Point(c.x - pan.x, c.y - pan.y));
      pan = c;
      return;
    }
    if (!draft) return;
    const p = cv.getPointer(opt.e);
    if (draft.type === "line") draft.set({ x2: p.x, y2: p.y });
    else draft.set({ left: Math.min(p.x, start.x), top: Math.min(p.y, start.y),
      width: Math.abs(p.x - start.x), height: Math.abs(p.y - start.y) });
    draft.setCoords();
    cv.requestRenderAll();
  });

  cv.on("mouse:up", (opt) => {
    if (tap) {
      const t = tap, c = client(opt.e);
      tap = null; pan = null;
      if (Math.hypot(c.x - t.c.x, c.y - t.c.y) < 12) openLogger(t.p);
      return;
    }
    if (pan) { pan = null; cv.setCursor("grab"); return; }
    if (!draft) return;
    const r = draft.getBoundingRect(true);
    if (r.width < 4 && r.height < 4) cv.remove(draft);
    else {
      if (kind(draft) === "room") { prepare(draft); cv.sendToBack(draft); }   // стены под мебелью и точками
      changed();
    }
    draft = null;
  });

  cv.on("path:created", (e) => { e.path.set({ data: { kind: "paint" } }); changed(); });
  cv.on("object:modified", (e) => {
    const o = e.target;
    if (!o || loading) return;
    const k = kind(o);
    if ((k === "item" || k === "tag" || k === "ac") && (Math.abs(o.scaleX - 1) > 0.001 || Math.abs(o.scaleY - 1) > 0.001)) rebuild(o);
    changed();
  });
  cv.on("text:editing:exited", () => changed());
  cv.on("selection:created", renderSel);
  cv.on("selection:updated", renderSel);
  cv.on("selection:cleared", renderSel);

  // колесо мыши / щипок на тачпаде Mac — приблизить; обычная прокрутка листает страницу
  cv.on("mouse:wheel", (opt) => {
    const e = opt.e;
    if (!e.ctrlKey && !e.metaKey) return;
    zoomTo(cv.getZoom() * Math.pow(0.99, e.deltaY), new fabric.Point(e.offsetX, e.offsetY));
    e.preventDefault(); e.stopPropagation();
  });

  // два пальца на телефоне — приблизить
  const el = cv.upperCanvasEl;
  const dist = (t) => Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY);
  el.addEventListener("touchstart", (e) => {
    if (e.touches.length === 2) {
      pinch = { d: dist(e.touches), z: cv.getZoom() };
      pan = null;
      tap = null;
      if (draft) { cv.remove(draft); draft = null; }
    }
  }, { passive: true });
  el.addEventListener("touchmove", (e) => {
    if (!pinch || e.touches.length !== 2) return;
    e.preventDefault();
    const r = el.getBoundingClientRect();
    const mx = (e.touches[0].clientX + e.touches[1].clientX) / 2 - r.left;
    const my = (e.touches[0].clientY + e.touches[1].clientY) / 2 - r.top;
    zoomTo(pinch.z * dist(e.touches) / pinch.d, new fabric.Point(mx, my));
  }, { passive: false });
  el.addEventListener("touchend", (e) => { if (e.touches.length < 2) pinch = null; });

  // ---------- отменить / вернуть ----------

  let hist = [], pos = -1, restoring = false;

  function objectsJSON() {
    const j = cv.toJSON(["data"]);
    j.objects = j.objects.filter((o) => !(o.data && o.data.kind === "marker"));
    delete j.backgroundImage;
    delete j.background;
    return j;
  }

  function markersMeta() {
    return [...markers.entries()].map(([ref, g]) => {
      const p = dotPos(g);
      return { ref, x: Math.round(p.x * 10) / 10, y: Math.round(p.y * 10) / 10, side: g.data.side };
    });
  }

  function snapshot() {
    if (restoring) return;
    const s = JSON.stringify({ c: objectsJSON(), m: markersMeta() });
    if (hist[pos] === s) return;
    hist = hist.slice(0, pos + 1);
    hist.push(s);
    if (hist.length > 60) hist.shift();
    pos = hist.length - 1;
    undoButtons();
  }

  function undoButtons() {
    $("undo").disabled = pos <= 0;
    $("redo").disabled = pos >= hist.length - 1;
  }

  function restore(i) {
    if (i < 0 || i >= hist.length) return;
    pos = i;
    restoring = true;
    const s = JSON.parse(hist[pos]);
    loadState(s.c, s.m, () => { restoring = false; refresh(); schedule(); undoButtons(); });
  }

  function loadState(json, list, done) {
    loading = true;
    cv.discardActiveObject();
    cv.loadFromJSON(json && json.objects ? json : { objects: [] }, () => {
      cv.backgroundColor = "#fff";
      if (bg) cv.backgroundImage = bg;
      markers.clear();
      cv.getObjects().forEach(prepare);
      for (const m of list || []) if (points[m.ref]) addMarker(m.ref, m.x, m.y, m.side);
      setMode(mode);
      cv.requestRenderAll();
      loading = false;
      if (done) done();
    });
  }

  // ---------- сохранение ----------

  let timer = null, saving = false, again = false, wait = 5000;

  function basePNG() {                         // весь план 1:1, без точек логгеров (их рисует сервер)
    const v = cv.viewportTransform, z = v[0];
    const hidden = [...markers.values()];
    hidden.forEach((m) => { m.visible = false; });
    const url = cv.toDataURL({ format: "png", left: v[4], top: v[5], width: W * z, height: H * z, multiplier: 1 / z });
    hidden.forEach((m) => { m.visible = true; });
    cv.requestRenderAll();                     // toDataURL отменяет отложенную перерисовку экрана
    return url;
  }

  function meta() {
    return {
      markers: markersMeta(),
      legend: legendEntries().map((e) => ({ num: e.num, type: e.type, ref: e.ref, text: e.text })),
      ac: hasAC(), romans: romans(),
    };
  }

  function schedule() {
    clearTimeout(timer);
    setStatus("Есть изменения…");
    timer = setTimeout(saveNow, 900);
  }

  async function saveNow() {
    clearTimeout(timer);
    timer = null;
    if (saving) { again = true; return; }
    saving = true;
    setStatus("Сохраняю…", "busy");
    try {
      const body = JSON.stringify({ canvas: objectsJSON(), meta: meta(), base_png: basePNG() });
      const r = await fetch(`/visit/${D.visit}/scheme/save`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body,
      });
      const d = await r.json().catch(() => ({ ok: false, error: "ошибка сервера" }));
      if (!r.ok || !d.ok) throw Object.assign(new Error(d.error || "Не сохранилось"), { retry: r.status >= 500 });
      setStatus("Сохранено", "ok");
      wait = 5000;
    } catch (e) {
      saving = false;
      again = false;
      if (e instanceof TypeError || e.retry) {     // нет связи или сбой сервера — рисунок не теряем, повторяем
        setStatus(`Нет связи, не сохранено. Повторю через ${wait / 1000} с`, "err");
        clearTimeout(timer);
        timer = setTimeout(saveNow, wait);
        wait = Math.min(wait * 2, 30000);
      } else {
        setStatus(e.message.startsWith("Схема") ? e.message : "Не сохранено: " + e.message, "err");
      }
      return;
    }
    saving = false;
    if (again) { again = false; saveNow(); }
  }
  window.addEventListener("online", () => { if (timer) saveNow(); });

  function refresh() {
    renderLegend(legendEntries());
    renderTray();
    renderSel();
    cv.requestRenderAll();
  }

  function changed() {
    if (loading) return;
    snapshot();
    refresh();
    schedule();
  }

  let leaving = false;                         // уходим по кнопке «Заменить» / «Удалить план»
  window.addEventListener("pagehide", () => { if (timer && !leaving) saveNow(); });
  document.addEventListener("visibilitychange", () => { if (document.hidden && timer && !leaving) saveNow(); });
  window.addEventListener("beforeunload", (e) => {
    if (!leaving && (timer || saving)) { e.preventDefault(); e.returnValue = ""; }
  });

  // «Заменить план»: выбрали файл — дописать сохранение рисунка и сразу загрузить (рисунок останется)
  const replaceForm = document.getElementById("replace-plan");
  replaceForm.querySelector("input[type=file]").addEventListener("change", async (e) => {
    if (!e.target.files.length) return;
    if (timer) saveNow();
    while (saving) await new Promise((ok) => setTimeout(ok, 100));
    leaving = true;
    setStatus("Загружаю план…", "busy");
    if (replaceForm.requestSubmit) replaceForm.requestSubmit(); else replaceForm.submit();
  });
  // «Удалить план»: спросить; да — несохранённое уже не нужно
  document.getElementById("drop-plan").addEventListener("submit", (e) => {
    if (!window.confirm("Удалить план и всё, что на нём нарисовано? Помещения и точки в карточке аптеки останутся.")) {
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    clearTimeout(timer);
    timer = null;
    leaving = true;
  });
  // превью открываем со свежим рисунком
  document.querySelectorAll("[data-preview]").forEach((a) => a.addEventListener("click", () => { if (timer) saveNow(); }));

  // ---------- «＋ Логгер»: нажали на план — точка сразу в карточке и на схеме ----------

  function whereOptions() {
    const sel = lg.form.where;
    sel.innerHTML = "";
    const opt = (value, label) => { const o = document.createElement("option"); o.value = value; o.textContent = label; sel.appendChild(o); };
    for (const r of D.rooms) opt(`room:${r.id}`, `${r.numeral} – ${r.name}`);
    for (const f of D.fridges) opt(`fridge:${f.id}`, `Холодильник №${f.number}`);
    opt("new", "＋ Новое помещение");
    const has = (v) => [...sel.options].some((o) => o.value === v);
    sel.value = has(lg.last) ? lg.last : D.rooms.length ? `room:${D.rooms[0].id}` : "new";
    whereChanged();
  }

  function whereChanged() {
    const v = lg.form.where.value;
    $("lg-room-f").hidden = v !== "new";
    $("lg-shelf-f").hidden = !v.startsWith("fridge:");
    $("lg-h-f").hidden = v.startsWith("fridge:");
  }

  function lgError(text) {
    lg.err.textContent = text || "";
  }

  function openLogger(p) {
    lg.at = p;
    if (!lg.box.hidden) return;                 // окошко уже открыто — просто новое место, введённое не трогаем
    lg.form.reset();
    whereOptions();
    lgError("");
    lg.box.hidden = false;
    setTimeout(() => lg.form.logger.focus(), 30);
  }

  function closeLogger() {
    if (lg.busy) return;
    lg.box.hidden = true;
  }

  // все точки с сервера заново: подписи на схеме могли сдвинуться (полки продолжают номер помещения)
  function applyPoints(d) {
    D.points = d.points; D.rooms = d.rooms; D.fridges = d.fridges;
    for (const k of Object.keys(points)) delete points[k];
    for (const p of D.points) points[p.ref] = p;
    for (const k of Object.keys(fridges)) delete fridges[k];
    for (const f of D.fridges) fridges[f.id] = f;
    for (const [ref, g] of [...markers]) {
      const p = points[ref];
      if (!p || g.__label === labelKey(p)) continue;
      const at = dotPos(g), i = cv.getObjects().indexOf(g);
      const n = makeMarker(ref, g.data.side);
      cv.remove(g);
      putDot(n, at.x, at.y);
      prepare(n);
      cv.insertAt(n, i);
      markers.set(ref, n);
    }
    renderPalette();
  }

  function notice(lines) {
    const n = $("notice");
    n.textContent = (lines || []).join("\n");
  }

  lg.form.where.addEventListener("change", whereChanged);
  $("lg-cancel").addEventListener("click", () => { lgError(""); closeLogger(); });
  lg.form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (lg.busy) return;
    const f = lg.form;
    const body = { where: f.where.value, logger: f.logger.value.trim(), room_name: f.room_name.value.trim(),
                   height: f.height.value.trim(), shelf: f.shelf.value.trim() };
    if (!body.logger) { lgError("Введите номер логгера"); f.logger.focus(); return; }
    const before = new Set(D.rooms.map((r) => r.id));
    lg.busy = true;
    lg.ok.disabled = true;
    lg.ok.textContent = "Сохраняю…";
    lgError("");
    try {
      const r = await fetch(`/visit/${D.visit}/scheme/logger`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      const d = await r.json().catch(() => ({ ok: false, error: "Сбой сервера, ничего не потеряно — нажмите «Поставить» ещё раз" }));
      if (!r.ok || !d.ok) throw new Error(d.error || "Не сохранилось");
      const nr = d.rooms.find((x) => !before.has(x.id));
      lg.last = body.where === "new" ? (nr ? `room:${nr.id}` : "") : body.where;
      applyPoints(d);
      if (markers.has(d.ref)) { cv.remove(markers.get(d.ref)); markers.delete(d.ref); }
      addMarker(d.ref, lg.at.x, lg.at.y, "r");
      lg.busy = false;
      closeLogger();
      const p = points[d.ref];
      notice(d.warnings);
      changed();                                // схема сохранится сама
      setStatus(`Точка ${p ? p.main : ""} записана`, "ok");
    } catch (err) {
      lgError(err instanceof TypeError
        ? "Нет связи — ничего не потеряно. Нажмите «Поставить» ещё раз, когда появится интернет."
        : err.message);
    } finally {
      lg.busy = false;
      lg.ok.disabled = false;
      lg.ok.textContent = "Поставить";
    }
  });

  // ---------- кнопки и клавиши ----------

  document.querySelectorAll("[data-mode]").forEach((b) => { b.onclick = () => setMode(b.dataset.mode); });
  document.querySelectorAll("[data-thick]").forEach((b) => {
    b.onclick = () => {
      thick = Number(b.dataset.thick);
      document.querySelectorAll("[data-thick]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      if (cv.isDrawingMode) cv.freeDrawingBrush.width = thick;
    };
  });
  $("undo").onclick = () => restore(pos - 1);
  $("redo").onclick = () => restore(pos + 1);
  $("zoom-in").onclick = () => zoomTo(cv.getZoom() * 1.25);
  $("zoom-out").onclick = () => zoomTo(cv.getZoom() / 1.25);
  $("zoom-fit").onclick = () => cv.setViewportTransform([fit, 0, 0, fit, 0, 0]);

  document.addEventListener("keydown", (e) => {
    const o = cv.getActiveObject();
    const typing = (o && o.isEditing) || /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName);
    if (e.key === "Escape" && !lg.box.hidden) { closeLogger(); return; }
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z" && !typing) {
      e.preventDefault();
      restore(e.shiftKey ? pos + 1 : pos - 1);
    } else if ((e.key === "Delete" || e.key === "Backspace") && o && !typing) {
      e.preventDefault();
      removeObj(o);
    }
  });

  let resizeTimer = null;
  window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(layout, 150); });

  // ---------- старт ----------

  layout();
  renderPalette();
  fabric.Image.fromURL(D.plan, (img) => {
    bg = img;
    img.set({ originX: "left", originY: "top", scaleX: W / img.width, scaleY: H / img.height, selectable: false, evented: false });
    loadState(D.canvas, (D.meta && D.meta.markers) || [], () => {
      snapshot();
      refresh();
      if (D.stale) saveNow();                    // новый план: сразу сохранить картинку для документов
    });
  });
})();
