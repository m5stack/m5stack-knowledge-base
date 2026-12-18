import { button, el } from './core.js';

const unsupported = '仅支持有效的二进制 STL。可返回详情下载原件。';
const complex = '当前浏览器无法预览此结构。可返回详情下载原件。';

// The caller has verified the exact byte length and SHA-256. Ignore the opaque
// header, recorded normals and attribute fields. Coordinates have no fixed unit.
function parse(data) {
  const view = new DataView(data);
  const count = data.byteLength >= 84 && view.getUint32(80, true);
  if (!count || 84 + count * 50 !== data.byteLength) throw new Error(unsupported);
  const points = new Float32Array(count * 9);
  const min = [Infinity, Infinity, Infinity];
  const max = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < count; i++) {
    const base = 84 + i * 50 + 12;
    for (let j = 0; j < 9; j++) {
      const value = view.getFloat32(base + j * 4, true);
      if (!Number.isFinite(value)) throw new Error(unsupported);
      points[i * 9 + j] = value;
      min[j % 3] = Math.min(min[j % 3], value);
      max[j % 3] = Math.max(max[j % 3], value);
    }
  }
  const spans = min.map((a, i) => max[i] - a);
  const size = Math.max(...spans);
  if (!size) throw new Error(unsupported);
  const center = min.map((a, i) => (max[i] + a) * .5);
  for (let i = 0; i < points.length; i++) points[i] = (points[i] - center[i % 3]) / size;
  return points;
}

// An orthographic camera. Rotate its basis about the screen axes so that a
// rightward drag always turns the visible side toward the right, even on mobile.
function rotate(matrix, first, second, angle) {
  const c = Math.cos(angle), s = Math.sin(angle);
  for (let k = 0; k < 3; k++) {
    const a = matrix[first + k], b = matrix[second + k];
    matrix[first + k] = c * a + s * b;
    matrix[second + k] = -s * a + c * b;
  }
}

function project(points, projected, m) {
  let w = 0, h = 0;
  for (let i = 0; i < points.length; i += 3) {
    const x = points[i], y = points[i + 1], z = points[i + 2];
    projected[i] = m[0] * x + m[1] * y + m[2] * z;
    projected[i + 1] = m[3] * x + m[4] * y + m[5] * z;
    projected[i + 2] = m[6] * x + m[7] * y + m[8] * z;
    w = Math.max(w, Math.abs(projected[i]));
    h = Math.max(h, Math.abs(projected[i + 1]));
  }
  return [w, h];
}

function buffers(ctx, width, height) {
  const count = width * height;
  ctx.canvas.width = width;
  ctx.canvas.height = height;
  return {
    width, height,
    image: ctx.createImageData(width, height),
    depth: new Float32Array(count),
    light: new Uint8ClampedArray(count),
  };
}

// Flat shading from actual geometry, two-sided for open shells. A depth buffer
// hides internal faces regardless of winding or the order in the source file.
function rasterize(frame, p, scale, cx, cy) {
  const { width, height, depth, light } = frame;
  depth.fill(-Infinity);
  // Also bound work for small files with thousands of overlapping giant faces.
  let budget = width * height * 24 + 2000000;
  for (let i = 0; i < p.length; i += 9) {
    let a = i, b = i + 3, c = i + 6;
    if (p[a + 1] > p[b + 1]) { a = b; b = i; }
    if (p[b + 1] > p[c + 1]) { const t = b; b = c; c = t; }
    if (p[a + 1] > p[b + 1]) { const t = a; a = b; b = t; }
    const ax = p[a] * scale + cx, ay = p[a + 1] * scale + cy;
    const bx = p[b] * scale + cx, by = p[b + 1] * scale + cy;
    const ex = p[c] * scale + cx, ey = p[c + 1] * scale + cy;
    const first = Math.max(0, Math.ceil(ay)), last = Math.min(height, Math.ceil(ey));
    if (first >= last || Math.max(ax, bx, ex) < 0 || Math.min(ax, bx, ex) >= width) continue;
    const area = (bx - ax) * (ey - ay) - (ex - ax) * (by - ay);
    if (Math.abs(area) < 1e-7) continue;
    const az = p[a + 2] * scale;
    const dz1 = p[b + 2] * scale - az, dz2 = p[c + 2] * scale - az;
    const dx = (dz1 * (ey - ay) - dz2 * (by - ay)) / area;
    const dy = (dz2 * (bx - ax) - dz1 * (ex - ax)) / area;
    const nz = 1 / Math.sqrt(1 + dx * dx + dy * dy);
    const nx = -dx * nz, ny = -dy * nz;
    const key = Math.max(0, -.48 * nx - .72 * ny + .50 * nz);
    const fill = Math.max(0, .85 * nx - .35 * ny + .32 * nz);
    const gloss = Math.pow(Math.max(0, -.26 * nx - .45 * ny + .85 * nz), 26);
    const shade = 46 + 118 * key + 45 * fill + 24 * nz + 36 * gloss;
    const long = (ex - ax) / (ey - ay);
    const upper = (bx - ax) / (by - ay), lower = (ex - bx) / (ey - by);
    for (let y = first; y < last; y++) {
      const u = ax + (y - ay) * long;
      const v = y < by ? ax + (y - ay) * upper : bx + (y - by) * lower;
      const start = Math.max(0, Math.ceil(Math.min(u, v)));
      const end = Math.min(width, Math.ceil(Math.max(u, v)));
      budget -= 1 + Math.max(0, end - start);
      if (budget < 0) throw new Error(complex);
      let z = az + (start - ax) * dx + (y - ay) * dy;
      for (let x = start, pos = y * width + x; x < end; x++, pos++, z += dx) {
        if (z > depth[pos]) {
          depth[pos] = z;
          light[pos] = shade;
        }
      }
    }
  }
}

// Resolve depth discontinuities and narrow recesses without drawing the
// triangulation on flat panels. The browser downsamples the idle frame.
function finish(frame) {
  const { width, height, depth, light, image } = frame;
  const pixels = image.data;
  const r = Math.max(3, Math.round(width / 130)), row = r * width;
  let hits = 0;
  for (let i = 0, j = 0; i < depth.length; i++, j += 4) {
    const z = depth[i];
    if (z === -Infinity) {
      pixels[j + 3] = 0;
      continue;
    }
    hits++;
    const x = i % width;
    let v = light[i] * (1.09 - .13 * i / depth.length - .04 * x / width);
    if ((x > 0 && x + 1 < width && Math.abs(depth[i - 1] + depth[i + 1] - 2 * z) > 1)
        || Math.abs(depth[i - width] + depth[i + width] - 2 * z) > 1) v *= .62;
    const across = x >= r && x + r < width ? depth[i - r] + depth[i + r] : -Infinity;
    const down = i >= row && i < (height - r) * width ? depth[i - row] + depth[i + row] : -Infinity;
    const recess = Math.max(across, down) - 2 * z;
    if (recess > 0) v *= 1 - Math.min(.26, recess / (4 * r));
    pixels[j] = .89 * v - 33;
    pixels[j + 1] = .88 * v + 22;
    pixels[j + 2] = .76 * v + 64;
    pixels[j + 3] = 255;
  }
  return hits;
}

function axes(ctx, m, ratio) {
  ctx.save();
  ctx.scale(ratio, ratio);
  ctx.translate(36, ctx.canvas.height > ctx.canvas.width ? 36 : ctx.canvas.height / ratio - 36);
  ctx.lineWidth = 1.6;
  ctx.font = '600 11px sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  for (const i of [0, 1, 2].sort((a, b) => m[6 + a] - m[6 + b])) {
    const x = m[i], y = m[i + 3];
    if (Math.abs(x) + Math.abs(y) < .25) continue;
    ctx.strokeStyle = ctx.fillStyle = ['#ac414b', '#117655', '#0064c2'][i];
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.lineTo(x * 20, y * 20);
    ctx.stroke();
    ctx.fillText('XYZ'[i], x * 27, y * 27);
  }
  ctx.restore();
}

export function showStructure(content, data, signal, failed) {
  let points = parse(data);
  let projected = new Float32Array(points.length);
  const count = points.length / 9;
  const canvas = el('canvas', 'structure-view');
  canvas.tabIndex = 0;
  canvas.setAttribute('aria-label', '三维结构视图');
  canvas.setAttribute('aria-keyshortcuts', 'ArrowUp ArrowDown ArrowLeft ArrowRight + - Home');
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error(complex);
  const ratio = el('output', '', '100%');
  ratio.setAttribute('aria-label', '缩放比例');
  let matrix, zoom = 1, x = 0, y = 0, pan = false, rotated = false;
  let frame, animation, settle, stopped = false, moving = false;
  const pointers = new Map();
  const hint = el('p', 'sub');
  hint.id = content.closest('dialog').getAttribute('aria-labelledby') + '-help';
  canvas.setAttribute('aria-describedby', hint.id);
  const mode = button('平移', () => setPan(!pan));
  const minus = button('−', () => magnify(1 / 1.25));
  const plus = button('+', () => magnify(1.25));
  minus.setAttribute('aria-label', '缩小');
  plus.setAttribute('aria-label', '放大');
  const controls = el('div', 'structure-controls', minus, ratio, plus, mode, button('复位', reset));
  const footer = el('div', 'structure-footer', hint, controls);
  content.append(canvas, footer);

  function setPan(on) {
    pan = on;
    mode.setAttribute('aria-pressed', String(pan));
    canvas.classList.toggle('pan', pan);
    hint.textContent = `拖动或方向键${pan ? '平移' : '旋转'}，双指或滚轮缩放。`;
  }

  function orient() {
    const azimuth = Math.PI + .55, elevation = .47;
    const c = Math.cos(azimuth), s = Math.sin(azimuth);
    const u = Math.sin(elevation), v = Math.cos(elevation);
    matrix = [c, s, 0, s * u, -c * u, -v, s * v, -c * v, u];
    const [w, h] = project(points, projected, matrix);
    // Keep the entire assembly, including widely separated parts. Use the
    // longer viewport axis for elongated models, without rearranging them.
    if ((w > 1.4 * h && canvas.clientHeight > canvas.clientWidth)
        || (h > 1.4 * w && canvas.clientHeight < canvas.clientWidth)) rotate(matrix, 0, 3, Math.PI / 2);
  }

  function reset() {
    orient();
    rotated = false;
    x = y = 0;
    zoom = 1;
    setPan(false);
    schedule();
  }

  function render() {
    animation = null;
    if (stopped) return;
    try {
      const w = canvas.clientWidth, h = canvas.clientHeight;
      if (!w || !h) return;
      const sample = Math.min(moving ? 1 : 2, Math.sqrt((moving ? 220000 : 2100000) / (w * h)));
      // Round down on both axes so the pixel and scan-conversion budgets stay hard limits.
      const width = Math.floor(w * sample), height = Math.floor(h * sample);
      if (frame?.width !== width || frame.height !== height) frame = buffers(ctx, width, height);
      const [rx, ry] = project(points, projected, matrix);
      const scale = .45 * Math.min(width / rx, height / ry) * zoom;
      const limitX = .35 + rx * scale / width, limitY = .35 + ry * scale / height;
      x = Math.min(limitX, Math.max(-limitX, x));
      y = Math.min(limitY, Math.max(-limitY, y));
      rasterize(frame, projected, scale, width * (.5 + x), height * (.5 + y));
      const hits = finish(frame);
      if (!hits && !canvas.hasAttribute('data-ready')) throw new Error(unsupported);
      ctx.putImageData(frame.image, 0, 0);
      axes(ctx, matrix, sample);
      canvas.setAttribute('data-ready', 'true');
    } catch (error) {
      dispose();
      failed(error.message === unsupported ? unsupported : complex);
    }
  }

  function schedule(active = false) {
    if (stopped) return;
    moving = active;
    clearTimeout(settle);
    if (active) settle = setTimeout(() => schedule(), 140);
    if (animation == null) animation = requestAnimationFrame(render);
    ratio.textContent = Math.round(zoom * 100) + '%';
    minus.disabled = zoom <= .4;
    plus.disabled = zoom >= 8;
  }

  function magnify(factor, at, active = false) {
    const target = Math.max(.4, Math.min(8, zoom * factor));
    const bounds = canvas.getBoundingClientRect();
    const px = at ? (at.clientX - bounds.left) / bounds.width - .5 : 0;
    const py = at ? (at.clientY - bounds.top) / bounds.height - .5 : 0;
    x = px + (x - px) * target / zoom;
    y = py + (y - py) * target / zoom;
    zoom = target;
    schedule(active);
  }

  function move(dx, dy, translate) {
    if (translate) {
      x += dx / canvas.clientWidth;
      y += dy / canvas.clientHeight;
    } else {
      rotated = true;
      const step = Math.PI / Math.min(canvas.clientWidth, canvas.clientHeight);
      rotate(matrix, 0, 6, dx * step);
      rotate(matrix, 3, 6, dy * step);
    }
    schedule(true);
  }

  canvas.addEventListener('pointerdown', event => {
    if (event.button !== 0 || pointers.size >= 2) return;
    canvas.focus({ preventScroll: true });
    canvas.setPointerCapture(event.pointerId);
    pointers.set(event.pointerId, event);
  }, { signal });
  canvas.addEventListener('pointermove', event => {
    const prev = pointers.get(event.pointerId);
    if (!prev) return;
    pointers.set(event.pointerId, event);
    const dx = event.clientX - prev.clientX, dy = event.clientY - prev.clientY;
    if (pointers.size === 1) move(dx, dy, pan || event.shiftKey);
    else {
      const other = Array.from(pointers.values()).find(p => p !== event);
      const distance = p => Math.hypot(p.clientX - other.clientX, p.clientY - other.clientY);
      const before = distance(prev), after = distance(event);
      if (before > 4 && after > 4) magnify(after / before, other, true);
    }
  }, { signal });
  canvas.addEventListener('lostpointercapture', event => {
    pointers.delete(event.pointerId);
    if (!pointers.size) schedule();
  }, { signal });
  canvas.addEventListener('wheel', event => {
    if (event.ctrlKey || event.metaKey || !event.deltaY) return;
    event.preventDefault();
    const speed = event.deltaMode ? .08 : .002;
    magnify(Math.exp(Math.max(-.28, Math.min(.28, -event.deltaY * speed))), event, true);
  }, { passive: false, signal });
  canvas.addEventListener('dblclick', event => magnify(2, event), { signal });
  canvas.addEventListener('keydown', event => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const step = Math.min(canvas.clientWidth, canvas.clientHeight) / 15;
    switch (event.key) {
      case 'ArrowLeft': move(-step, 0, pan || event.shiftKey); break;
      case 'ArrowRight': move(step, 0, pan || event.shiftKey); break;
      case 'ArrowUp': move(0, -step, pan || event.shiftKey); break;
      case 'ArrowDown': move(0, step, pan || event.shiftKey); break;
      case '+': case '=': magnify(1.25); break;
      case '-': magnify(1 / 1.25); break;
      case '0': case 'Home': reset(); break;
      default: return;
    }
    event.preventDefault();
  }, { signal });

  const observer = new ResizeObserver(() => {
    if (!rotated && zoom === 1 && !x && !y) orient();
    schedule();
  });
  function dispose() {
    stopped = true;
    observer.disconnect();
    cancelAnimationFrame(animation);
    clearTimeout(settle);
    pointers.clear();
    points = projected = frame = null;
    canvas.width = canvas.height = 0;
    canvas.remove();
    footer.remove();
  }
  signal.addEventListener('abort', dispose, { once: true });
  reset();
  observer.observe(canvas);
  canvas.focus({ preventScroll: true });
  return count;
}
