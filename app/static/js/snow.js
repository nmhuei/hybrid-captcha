// Decorative canvas snowfall. The pages work without this file (CSS snow stays as fallback).
// Every flake has its own depth, weight, way of falling and spin, and is carried by a shared wind field.
(() => {
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  const root = document.documentElement;
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  canvas.id = "snowfall";
  canvas.setAttribute("aria-hidden", "true");
  canvas.style.cssText = "position:fixed;inset:0;width:100%;height:100%;z-index:-1;pointer-events:none";

  const TAU = Math.PI * 2;
  const rand = (a, b) => a + Math.random() * (b - a);
  const pick = (list) => list[Math.floor(Math.random() * list.length)];

  /* ---------- Flake images, drawn once ---------- */

  function sprite(size, draw) {
    const c = document.createElement("canvas");
    c.width = c.height = size;
    const g = c.getContext("2d");
    g.translate(size / 2, size / 2);
    g.scale(size / 100, size / 100);
    draw(g);
    return c;
  }

  function dot(core) {
    return sprite(64, (g) => {
      const fill = g.createRadialGradient(0, 0, 0, 0, 0, 50);
      fill.addColorStop(0, "rgba(255,255,255,1)");
      fill.addColorStop(core, "rgba(255,255,255,.8)");
      fill.addColorStop(1, "rgba(255,255,255,0)");
      g.fillStyle = fill;
      g.fillRect(-50, -50, 100, 100);
    });
  }

  // Branches are [distance from centre, length]; a plate is a small hexagon in the middle.
  const designs = [
    { width: 5, plate: 0, branches: [[20, 13], [32, 10]] },
    { width: 5, plate: 13, branches: [[28, 14]] },
    { width: 6, plate: 0, branches: [[24, 16]] },
    { width: 4.5, plate: 9, branches: [[18, 9], [28, 12], [37, 7]] },
  ];

  function crystal(size, { width, plate, branches }) {
    return sprite(size, (g) => {
      g.strokeStyle = "#fff";
      g.lineCap = g.lineJoin = "round";
      // Thicker lines on small sprites keep the arms visible.
      g.lineWidth = width * (size < 40 ? 1.5 : 1);
      g.shadowColor = "rgba(210,232,255,.7)";
      g.shadowBlur = size / 14;
      for (let i = 0; i < 6; i++) {
        g.beginPath();
        g.moveTo(0, 0);
        g.lineTo(0, -44);
        for (const [at, length] of branches) {
          g.moveTo(-length * 0.8, -at - length * 0.6);
          g.lineTo(0, -at);
          g.lineTo(length * 0.8, -at - length * 0.6);
        }
        if (plate) {
          g.moveTo(0, -plate);
          g.lineTo(plate * Math.sin(TAU / 6), -plate * Math.cos(TAU / 6));
        }
        g.stroke();
        g.rotate(TAU / 6);
      }
    });
  }

  const powder = dot(0.45);
  const haze = dot(0.05);
  // Two sizes of each design, so that small flakes are not shrunk from a large image and left grainy.
  const crystals = designs.map((d) => ({ small: crystal(32, d), large: crystal(72, d) }));

  /* ---------- Wind ---------- */

  // A sum of moving waves used as a stream function. Taking its curl gives air that swirls
  // but never bunches flakes together or pulls them apart.
  const eddies = [900, 620, 410, 260, 170].map((length, i) => {
    const angle = rand(0, TAU);
    return {
      kx: (Math.cos(angle) * TAU) / length,
      ky: (Math.sin(angle) * TAU) / length,
      drift: rand(0.15, 0.4) * (i % 2 ? 1 : -1) * (1 + i * 0.35),
      phase: rand(0, TAU),
      speed: [15, 13, 10, 8, 6][i],
      k: TAU / length,
    };
  });
  const air = { x: 0, y: 0 };

  function sampleAir(x, y) {
    air.x = air.y = 0;
    for (const e of eddies) {
      const slope = Math.cos(e.kx * x + e.ky * y + e.drift * clock + e.phase) * e.speed;
      air.x += slope * (e.ky / e.k);
      air.y -= slope * (e.kx / e.k);
    }
  }

  // A steady breeze with slow swells, plus a gust now and then that builds quickly and fades slowly.
  let gust = 0, gustTarget = 0, nextGust = rand(5, 10);
  function breeze(dt) {
    if (clock > nextGust) {
      gustTarget = rand(22, 50);
      nextGust = clock + rand(9, 18);
    }
    gustTarget *= Math.exp(-dt / 2.2);
    gust += (gustTarget - gust) * (1 - Math.exp(-dt / 0.9));
    return 13 + 7 * Math.sin(clock * 0.21) + 4 * Math.sin(clock * 0.53 + 1.3) + gust;
  }

  /* ---------- Flakes ---------- */

  let width = 0, height = 0, ratio = 1, flakes = [], frame = 0, last = 0, clock = 0;

  function makeFlake(anywhere) {
    const depth = Math.random() ** 2.1; // 0 is far away, 1 is close; most are far
    const near = depth > 0.93;
    const isCrystal = !near && depth > 0.3 && Math.random() < 0.55;
    const scale = 0.35 + depth * 1.05;
    // How it falls: powder drifts, crystals rock side to side, spiral down or tumble over.
    const style = isCrystal ? pick(["rock", "rock", "spiral", "tumble"]) : pick(["drift", "drift", "spiral"]);
    return {
      depth, scale, style, isCrystal,
      x: rand(-0.15 * width, width),
      y: anywhere ? rand(0, height) : rand(-60, -20),
      vx: 0, vy: 0,
      image: isCrystal ? pick(crystals) : near ? haze : powder,
      size: isCrystal ? rand(9, 15) * (0.6 + depth) : near ? rand(14, 24) : rand(1.8, 3.4) * (0.7 + depth * 1.3),
      alpha: near ? rand(0.12, 0.26) : 0.35 + depth * 0.6,
      fall: rand(30, 46) * scale * (style === "tumble" ? 1.2 : style === "rock" ? 0.88 : 1),
      inertia: rand(0.25, 0.5) + depth * 0.5, // seconds needed to follow the wind
      swing: rand(10, 24) * scale,
      rate: rand(0.9, 1.9) * (style === "tumble" ? 1.3 : 1),
      phase: rand(0, TAU),
      angle: rand(0, TAU),
      spin: rand(0.15, 0.7) * (Math.random() < 0.5 ? -1 : 1),
      squash: 1,
    };
  }

  function move(f, wind, dt) {
    f.phase += f.rate * dt;
    // Nearer flakes cross the same eddy faster on screen, so sample it in their own scale.
    sampleAir(f.x / f.scale, f.y / f.scale);
    let targetX = (wind + air.x) * f.scale;
    let targetY = f.fall + air.y * f.scale * 0.6;
    const side = Math.cos(f.phase);

    if (f.style === "rock") {
      // Like a leaf: it glides sideways, slows at each end of the swing and drops through the middle.
      targetX += side * f.swing * f.rate;
      targetY *= 0.72 + 0.5 * side * side;
      f.angle += (f.spin * 0.35 + side * 0.5) * dt;
      f.squash = 0.78 + 0.22 * Math.abs(side);
    } else if (f.style === "spiral") {
      targetX += side * f.swing * f.rate * 0.8;
      targetY += Math.sin(f.phase) * f.swing * f.rate * 0.35;
      f.angle += f.spin * 1.4 * dt;
      f.squash = 0.86 + 0.14 * side;
    } else if (f.style === "tumble") {
      // Turning edge-on makes it narrow and lets it fall faster.
      f.squash = Math.max(0.18, Math.abs(side));
      targetY *= 1.25 - 0.4 * f.squash;
      targetX += Math.sin(f.phase * 0.5) * f.swing * 0.5;
      f.angle += f.spin * dt;
    }

    const follow = 1 - Math.exp(-dt / f.inertia);
    f.vx += (targetX - f.vx) * follow;
    f.vy += (targetY - f.vy) * follow;
    f.x += f.vx * dt;
    f.y += f.vy * dt;

    const edge = f.size + 20;
    if (f.y > height + edge) Object.assign(f, makeFlake(false));
    if (f.x > width + edge) f.x = -edge;
    else if (f.x < -0.15 * width - edge) f.x = width + edge;
  }

  function paint(f) {
    const half = f.size / 2;
    if (!f.isCrystal) {
      ctx.globalAlpha = f.alpha;
      ctx.drawImage(f.image, f.x - half, f.y - half, f.size, f.size);
      return;
    }
    // Brightest when it faces the viewer.
    ctx.globalAlpha = f.alpha * (0.55 + 0.45 * f.squash);
    const cos = Math.cos(f.angle) * ratio, sin = Math.sin(f.angle) * ratio;
    ctx.setTransform(cos * f.squash, sin * f.squash, -sin, cos, f.x * ratio, f.y * ratio);
    ctx.drawImage(f.size * ratio > 20 ? f.image.large : f.image.small, -half, -half, f.size, f.size);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  }

  function render(dt) {
    clock += dt;
    const wind = breeze(dt);
    ctx.clearRect(0, 0, width, height);
    for (const f of flakes) {
      move(f, wind, dt);
      paint(f);
    }
    ctx.globalAlpha = 1;
  }

  function resize() {
    ratio = Math.min(devicePixelRatio || 1, 2);
    width = innerWidth;
    height = innerHeight;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.imageSmoothingQuality = "high";
    // Keep the flakes already falling; only add or drop the difference.
    const total = Math.min(380, Math.max(70, Math.round((width * height) / 3900)));
    flakes.length = Math.min(flakes.length, total);
    while (flakes.length < total) flakes.push(makeFlake(true));
    flakes.sort((a, b) => a.depth - b.depth);
    render(0);
  }

  function tick(now) {
    const dt = last ? Math.min((now - last) / 1000, 0.05) : 0;
    last = now;
    render(dt);
    frame = requestAnimationFrame(tick);
  }

  // Follows the pause button (class on <html>) and the reduced-motion setting.
  function sync() {
    canvas.hidden = motion.matches;
    const run = !motion.matches && !root.classList.contains("snow-paused");
    if (run && !frame) { last = 0; frame = requestAnimationFrame(tick); }
    if (!run && frame) { cancelAnimationFrame(frame); frame = 0; }
  }

  document.body.appendChild(canvas);
  root.classList.add("canvas-snow");
  resize();
  for (let i = 0; i < 60; i++) render(0.05); // let speeds settle before the first frame
  addEventListener("resize", resize);
  motion.addEventListener("change", sync);
  new MutationObserver(sync).observe(root, { attributes: true, attributeFilter: ["class"] });
  sync();
})();
