// Decorative fire on the lower half of the logo. The plain logo stays underneath and works without this file.
(() => {
  const mark = document.querySelector(".wordmark");
  const svg = mark?.querySelector("svg");
  const text = [...(mark?.childNodes ?? [])].find((n) => n.nodeType === Node.TEXT_NODE && n.data.trim());
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  if (!svg || !text || !ctx) return;

  const BURNING = "BQA"; // the end of the name that is on fire
  const STOPS = ["#3a0a78", "#8a1fc8", "#e8307a", "#ff8a2a", "#ffe48a"]; // cool tips to hot base
  const GLOW = "232, 72, 110";
  const MARGIN = 20; // room around the logo for the glow and sparks, in CSS pixels
  const MAX_SPARKS = 7;
  const FRAME_MS = 40;

  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  const root = document.documentElement;
  const layer = document.createElement("canvas"); // fire only
  const shape = document.createElement("canvas"); // every burning part, whole
  canvas.setAttribute("aria-hidden", "true");
  canvas.className = "logo-fire";

  const clamp = (v, low, high) => Math.min(high, Math.max(low, v));
  const smooth = (from, to, v) => {
    const t = clamp((v - from) / (to - from), 0, 1);
    return t * t * (3 - 2 * t);
  };

  /* ---------- Colour and noise ---------- */

  const colours = new Uint8Array(256 * 3);
  const rgb = STOPS.map((hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)));
  for (let i = 0; i < 256; i++) {
    const at = (i / 255.01) * (rgb.length - 1);
    const k = Math.floor(at);
    for (let c = 0; c < 3; c++) colours[i * 3 + c] = rgb[k][c] + (rgb[k + 1][c] - rgb[k][c]) * (at - k);
  }

  const grid = Float32Array.from({ length: 65536 }, Math.random);
  const cell = (x, y) => grid[((y & 255) << 8) | (x & 255)];
  function noise(x, y) {
    const a = Math.floor(x), b = Math.floor(y);
    const u = smooth(0, 1, x - a), v = smooth(0, 1, y - b);
    const top = cell(a, b) * (1 - u) + cell(a + 1, b) * u;
    const bottom = cell(a, b + 1) * (1 - u) + cell(a + 1, b + 1) * u;
    return top * (1 - v) + bottom * v;
  }
  const turbulence = (x, y) =>
    noise(x, y) * 0.55 + noise(x * 2.1 + 7, y * 2.1) * 0.3 + noise(x * 4.3, y * 4.3 + 3) * 0.15;

  /* ---------- Parts that burn ---------- */

  let pixels = [], image = null, ratio = 1, width = 0, height = 0;

  // Each part burns over its own lower half, so its covered rows are measured separately.
  // A higher warmth starts from a brighter colour, which keeps small white letters readable.
  function addPart(draw, unit, warmth) {
    const part = document.createElement("canvas");
    part.width = width;
    part.height = height;
    const g = part.getContext("2d", { willReadFrequently: true });
    g.scale(ratio, ratio);
    g.fillStyle = g.strokeStyle = "#fff";
    draw(g);
    const data = g.getImageData(0, 0, width, height).data;
    const covered = [];
    let top = height, bottom = 0;
    for (let i = 0; i < width * height; i++) {
      const alpha = data[i * 4 + 3];
      if (!alpha) continue;
      const y = Math.floor(i / width);
      if (alpha > 127) {
        top = Math.min(top, y);
        bottom = Math.max(bottom, y);
      }
      covered.push({ i, alpha, row: y, x: (i % width) / unit * 0.19, y: y / unit * 0.112, warmth });
    }
    for (const p of covered) p.depth = (p.row - top) / Math.max(1, bottom - top);
    pixels.push(...covered);
    shape.getContext("2d").drawImage(part, 0, 0);
  }

  function drawPath(g, path, box) {
    const m = path.getCTM(), scale = box.width / svg.clientWidth;
    g.translate(box.left, box.top);
    g.scale(scale, scale);
    g.transform(m.a, m.b, m.c, m.d, m.e, m.f);
  }

  function build() {
    const box = mark.getBoundingClientRect();
    ratio = Math.max(2, Math.min(devicePixelRatio || 1, 3));
    width = Math.ceil((box.width + MARGIN * 2) * ratio);
    height = Math.ceil((box.height + MARGIN * 2) * ratio);
    for (const c of [canvas, layer, shape]) {
      c.width = width;
      c.height = height;
    }
    canvas.style.width = width / ratio + "px";
    canvas.style.height = height / ratio + "px";
    pixels = [];
    image = new ImageData(width, height);

    const local = (r) => ({ left: r.left - box.left + MARGIN, top: r.top - box.top + MARGIN, width: r.width });
    const logo = local(svg.getBoundingClientRect());
    const unit = (logo.width / 64) * ratio;
    const [frame, letter] = [svg.querySelectorAll("g path"), svg.querySelector("path[fill-rule]")];
    addPart((g) => {
      g.lineWidth = 3.6;
      g.lineCap = g.lineJoin = "round";
      drawPath(g, frame[0], logo);
      for (const path of frame) g.stroke(new Path2D(path.getAttribute("d")));
    }, unit, 0.24);
    addPart((g) => {
      drawPath(g, letter, logo);
      g.fill(new Path2D(letter.getAttribute("d")), "evenodd");
    }, unit, 0.24);

    const style = getComputedStyle(mark);
    const start = text.data.indexOf(BURNING);
    if (start < 0) return;
    addPart((g) => {
      g.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
      const ascent = g.measureText(BURNING).fontBoundingBoxAscent;
      const range = document.createRange();
      // One letter at a time, at the place the browser gave it.
      for (let i = start; i < start + BURNING.length; i++) {
        range.setStart(text, i);
        range.setEnd(text, i + 1);
        const place = local(range.getBoundingClientRect());
        g.fillText(text.data[i], place.left, place.top + ascent);
      }
    }, unit, 0.4);
  }

  /* ---------- Sparks ---------- */

  let sparks = [];

  // Now and then a spark leaves the fire, rises on a wavering path, cools and goes out.
  function moveSparks(dt) {
    if (pixels.length && sparks.length < MAX_SPARKS && Math.random() < dt * 3.2) {
      const from = pixels[Math.floor(Math.random() * pixels.length)];
      if (from.depth > 0.4) {
        sparks.push({
          x: (from.i % width) / ratio, y: from.row / ratio, age: 0,
          life: 0.9 + Math.random() * 0.9, rise: 14 + Math.random() * 14,
          sway: 3 + Math.random() * 5, phase: Math.random() * 6.3, size: 0.55 + Math.random() * 0.5,
        });
      }
    }
    for (const s of sparks) {
      s.age += dt;
      s.y -= s.rise * dt;
      s.x += Math.cos(s.phase + s.age * 5) * s.sway * dt;
    }
    sparks = sparks.filter((s) => s.age < s.life);
  }

  function drawSparks() {
    ctx.save();
    ctx.scale(ratio, ratio);
    ctx.shadowColor = "#ff7a2a";
    ctx.shadowBlur = 4 * ratio;
    for (const s of sparks) {
      const left = 1 - s.age / s.life;
      ctx.globalAlpha = Math.min(1, left * 1.6);
      ctx.fillStyle = left > 0.5 ? "#ffd98a" : "#ff7d4a";
      ctx.beginPath();
      ctx.arc(s.x, s.y, s.size * (0.5 + left * 0.5), 0, 7);
      ctx.fill();
    }
    ctx.restore();
  }

  function render(time) {
    const out = image.data;
    for (const p of pixels) {
      const heat = p.depth * 1.7 - 0.66 + (turbulence(p.x, p.y + time * 2.2) - 0.5) * 1.45;
      const colour = Math.floor(clamp((p.warmth + heat * 0.72) * 255, 0, 255)) * 3;
      const at = p.i * 4;
      out[at] = colours[colour];
      out[at + 1] = colours[colour + 1];
      out[at + 2] = colours[colour + 2];
      out[at + 3] = p.alpha * smooth(0.12, 0.26, heat);
    }
    layer.getContext("2d").putImageData(image, 0, 0);

    ctx.clearRect(0, 0, width, height);
    ctx.save();
    ctx.shadowColor = `rgba(${GLOW}, ${0.6 + 0.15 * Math.sin(time * 7)})`;
    ctx.shadowBlur = 7 * ratio;
    ctx.drawImage(layer, 0, 0);
    ctx.restore();
    // The glow belongs behind the logo: clear it from the lettering, then put the fire back.
    ctx.globalCompositeOperation = "destination-out";
    ctx.drawImage(shape, 0, 0);
    ctx.globalCompositeOperation = "source-over";
    ctx.drawImage(layer, 0, 0);
    drawSparks();
  }

  /* ---------- Running ---------- */

  let request = 0, last = 0, clock = Math.random() * 100;

  function tick(now) {
    if (now - last >= FRAME_MS) {
      const dt = Math.min((now - last) / 1000, 0.1);
      clock += dt;
      moveSparks(dt);
      last = now;
      render(clock);
    }
    request = requestAnimationFrame(tick);
  }

  // Holds still with the snow: same pause button, same reduced-motion setting.
  function sync() {
    const run = !motion.matches && !root.classList.contains("snow-paused");
    if (run && !request) request = requestAnimationFrame(tick);
    if (!run && request) {
      cancelAnimationFrame(request);
      request = 0;
    }
  }

  function rebuild() {
    build();
    render(clock);
  }

  document.fonts.ready.then(() => {
    mark.append(canvas);
    rebuild();
    new ResizeObserver(rebuild).observe(mark);
    motion.addEventListener("change", sync);
    new MutationObserver(sync).observe(root, { attributes: true, attributeFilter: ["class"] });
    sync();
  });
})();
