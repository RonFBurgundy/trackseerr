import type { TasteMapArtist, TasteMapGenre, TasteMapLink } from '@/types/models';

/** Camera over the fixed taste-map world: `cx`/`cy` is the world point at the canvas centre, `scale` is CSS px per world unit. */
export interface MapCamera {
  cx: number;
  cy: number;
  scale: number;
}

export interface MapViewport {
  width: number;
  height: number;
  dpr: number;
}

export interface MapBounds {
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
}

export const MIN_ZOOM = 0.5;
export const MAX_ZOOM = 8;
/** Below this zoom (relative to fit) only owned lights and the strongest {@link TOP_LIGHTS} are drawn. */
export const DETAIL_ZOOM = 1.6;
/** Artist names show on every light above this zoom. */
export const NAMES_ZOOM = 3;
export const TOP_LIGHTS = 150;
export const HIT_RADIUS_PX = 14;

const AMBER = '229, 160, 13';
const WHITE = '244, 241, 232';
const MONO = 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
const SPRITE_SIZES = [16, 32, 64, 128] as const;

export function genreBounds(genres: readonly TasteMapGenre[]): MapBounds {
  if (genres.length === 0) return { minX: -500, maxX: 500, minY: -500, maxY: 500 };
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  for (const g of genres) {
    minX = Math.min(minX, g.x - g.radius);
    maxX = Math.max(maxX, g.x + g.radius);
    minY = Math.min(minY, g.y - g.radius);
    maxY = Math.max(maxY, g.y + g.radius);
  }
  return { minX, maxX, minY, maxY };
}

/** The camera that shows every island with a little margin. */
export function fitCamera(bounds: MapBounds, view: MapViewport): MapCamera {
  const w = Math.max(bounds.maxX - bounds.minX, 1);
  const h = Math.max(bounds.maxY - bounds.minY, 1);
  const scale = Math.min(view.width / w, view.height / h) * 0.92;
  return { cx: (bounds.minX + bounds.maxX) / 2, cy: (bounds.minY + bounds.maxY) / 2, scale: Math.max(scale, 0.01) };
}

export function clampCamera(cam: MapCamera, fitScale: number, bounds: MapBounds): MapCamera {
  return {
    scale: Math.min(Math.max(cam.scale, fitScale * MIN_ZOOM), fitScale * MAX_ZOOM),
    cx: Math.min(Math.max(cam.cx, bounds.minX), bounds.maxX),
    cy: Math.min(Math.max(cam.cy, bounds.minY), bounds.maxY),
  };
}

export function toScreen(cam: MapCamera, view: MapViewport, x: number, y: number): { sx: number; sy: number } {
  return { sx: view.width / 2 + (x - cam.cx) * cam.scale, sy: view.height / 2 + (y - cam.cy) * cam.scale };
}

export function toWorld(cam: MapCamera, view: MapViewport, sx: number, sy: number): { x: number; y: number } {
  return { x: cam.cx + (sx - view.width / 2) / cam.scale, y: cam.cy + (sy - view.height / 2) / cam.scale };
}

/** Zoom by `factor` keeping the world point under (sx, sy) where it is. */
export function zoomAround(cam: MapCamera, view: MapViewport, sx: number, sy: number, factor: number): MapCamera {
  const before = toWorld(cam, view, sx, sy);
  const scale = cam.scale * factor;
  return {
    scale,
    cx: before.x - (sx - view.width / 2) / scale,
    cy: before.y - (sy - view.height / 2) / scale,
  };
}

/** The camera that frames one island. */
export function islandCamera(genre: TasteMapGenre, view: MapViewport, fitScale: number): MapCamera {
  const wanted = Math.min(view.width, view.height) / (genre.radius * 2 * 1.5);
  return { cx: genre.x, cy: genre.y, scale: Math.min(Math.max(wanted, fitScale * DETAIL_ZOOM), fitScale * MAX_ZOOM) };
}

/** Owned lights plus the strongest {@link TOP_LIGHTS}: what stays drawn when zoomed out. */
export function overviewKeys(artists: readonly TasteMapArtist[]): Set<string> {
  const keys = new Set<string>();
  for (const a of artists) if (a.owned) keys.add(a.key);
  [...artists]
    .sort((a, b) => b.weight - a.weight)
    .slice(0, TOP_LIGHTS)
    .forEach((a) => keys.add(a.key));
  return keys;
}

export function lightRadius(weight: number, zoom: number): number {
  return (1.6 + 3.4 * weight) * Math.min(Math.sqrt(Math.max(zoom, 0.5)), 2.2);
}

/** Pre-rendered amber glow sprites, a few sizes, built once. */
export function buildGlowSprites(): HTMLCanvasElement[] {
  return SPRITE_SIZES.map((size) => {
    const c = document.createElement('canvas');
    c.width = size;
    c.height = size;
    const g = c.getContext('2d');
    if (!g) return c;
    const half = size / 2;
    const grad = g.createRadialGradient(half, half, 0, half, half, half);
    grad.addColorStop(0, 'rgba(255, 226, 150, 1)');
    grad.addColorStop(0.12, `rgba(${AMBER}, 0.95)`);
    grad.addColorStop(0.4, `rgba(${AMBER}, 0.22)`);
    grad.addColorStop(1, `rgba(${AMBER}, 0)`);
    g.fillStyle = grad;
    g.fillRect(0, 0, size, size);
    return c;
  });
}

function pickSprite(sprites: readonly HTMLCanvasElement[], devicePx: number): HTMLCanvasElement | undefined {
  return sprites.find((s) => s.width >= devicePx) ?? sprites[sprites.length - 1];
}

export interface DrawInput {
  genres: readonly TasteMapGenre[];
  artists: readonly TasteMapArtist[];
  links: readonly TasteMapLink[];
  /** Artists drawn when zoomed out. */
  overview: ReadonlySet<string>;
  selectedKey: string | null;
  selectedGenre: string | null;
  cam: MapCamera;
  fitScale: number;
  view: MapViewport;
  sprites: readonly HTMLCanvasElement[];
}

export function visibleArtists(input: DrawInput): TasteMapArtist[] {
  const zoom = input.cam.scale / input.fitScale;
  const detailed = zoom >= DETAIL_ZOOM;
  const { width, height } = input.view;
  const out: TasteMapArtist[] = [];
  for (const a of input.artists) {
    if (!detailed && !input.overview.has(a.key) && a.key !== input.selectedKey) continue;
    const { sx, sy } = toScreen(input.cam, input.view, a.x, a.y);
    if (sx < -40 || sy < -40 || sx > width + 40 || sy > height + 40) continue;
    out.push(a);
  }
  return out;
}

function drawHaze(ctx: CanvasRenderingContext2D, input: DrawInput, showLabels: boolean): void {
  for (const g of input.genres) {
    const { sx, sy } = toScreen(input.cam, input.view, g.x, g.y);
    const r = g.radius * input.cam.scale;
    const picked = g.name === input.selectedGenre;
    ctx.beginPath();
    ctx.arc(sx, sy, r, 0, Math.PI * 2);
    ctx.fillStyle = `rgba(${AMBER}, ${picked ? 0.08 : 0.04})`;
    ctx.fill();
    if (picked) {
      ctx.strokeStyle = `rgba(${AMBER}, 0.25)`;
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    if (showLabels) {
      ctx.fillStyle = 'rgba(163, 163, 163, 0.7)';
      ctx.fillText(g.name.toUpperCase(), sx, sy);
    }
  }
}

function drawLinks(ctx: CanvasRenderingContext2D, input: DrawInput, shown: ReadonlyMap<string, TasteMapArtist>): void {
  const dim = new Path2D();
  const bright = new Path2D();
  for (const l of input.links) {
    const a = shown.get(l.a);
    const b = shown.get(l.b);
    if (!a || !b) continue;
    const touches = l.a === input.selectedKey || l.b === input.selectedKey;
    const from = toScreen(input.cam, input.view, a.x, a.y);
    const to = toScreen(input.cam, input.view, b.x, b.y);
    const path = touches ? bright : dim;
    path.moveTo(from.sx, from.sy);
    path.lineTo(to.sx, to.sy);
  }
  ctx.lineWidth = 1;
  ctx.strokeStyle = `rgba(${AMBER}, 0.08)`;
  ctx.stroke(dim);
  ctx.strokeStyle = `rgba(${AMBER}, 0.35)`;
  ctx.stroke(bright);
}

function drawLights(ctx: CanvasRenderingContext2D, input: DrawInput, shown: readonly TasteMapArtist[]): void {
  const zoom = input.cam.scale / input.fitScale;
  const dpr = input.view.dpr;
  ctx.globalCompositeOperation = 'lighter';
  for (const a of shown) {
    if (!a.owned) continue;
    const { sx, sy } = toScreen(input.cam, input.view, a.x, a.y);
    const diameter = lightRadius(a.weight, zoom) * 6;
    const sprite = pickSprite(input.sprites, diameter * dpr);
    if (!sprite) continue;
    ctx.globalAlpha = 0.3 + 0.7 * a.weight;
    ctx.drawImage(sprite, sx - diameter / 2, sy - diameter / 2, diameter, diameter);
  }
  ctx.globalAlpha = 1;
  ctx.globalCompositeOperation = 'source-over';
  for (const a of shown) {
    if (a.owned) continue;
    const { sx, sy } = toScreen(input.cam, input.view, a.x, a.y);
    ctx.beginPath();
    ctx.arc(sx, sy, 1 + a.weight * 1.2, 0, Math.PI * 2);
    ctx.fillStyle = `rgba(${WHITE}, ${0.25 + 0.4 * a.weight})`;
    ctx.fill();
  }
}

function drawNames(ctx: CanvasRenderingContext2D, input: DrawInput, shown: readonly TasteMapArtist[]): void {
  const zoom = input.cam.scale / input.fitScale;
  ctx.textBaseline = 'top';
  for (const a of shown) {
    const picked = a.key === input.selectedKey;
    if (!picked && zoom < NAMES_ZOOM) continue;
    const { sx, sy } = toScreen(input.cam, input.view, a.x, a.y);
    const r = lightRadius(a.weight, zoom);
    if (picked) {
      ctx.beginPath();
      ctx.arc(sx, sy, r + 5, 0, Math.PI * 2);
      ctx.strokeStyle = `rgba(${AMBER}, 0.9)`;
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    ctx.fillStyle = `rgba(${WHITE}, ${picked ? 0.95 : 0.7})`;
    ctx.fillText(a.name, sx, sy + r + 7);
  }
}

/** Paint one frame. The canvas background and scan lines come from CSS, so this only draws the lights. */
export function drawMap(ctx: CanvasRenderingContext2D, input: DrawInput): void {
  const { width, height, dpr } = input.view;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.font = `500 10px ${MONO}`;
  if ('letterSpacing' in ctx) ctx.letterSpacing = '1.5px';
  drawHaze(ctx, input, true);
  const shown = visibleArtists(input);
  const byKey = new Map(shown.map((a) => [a.key, a] as const));
  drawLinks(ctx, input, byKey);
  drawLights(ctx, input, shown);
  if ('letterSpacing' in ctx) ctx.letterSpacing = '0px';
  drawNames(ctx, input, shown);
}

export type MapHit =
  | { kind: 'artist'; key: string }
  | { kind: 'genre'; name: string }
  | null;

/** What a tap at (sx, sy) landed on: the nearest light within reach, else the island under the finger, else nothing. */
export function hitTest(input: DrawInput, sx: number, sy: number): MapHit {
  let best: { key: string; dist: number } | null = null;
  const zoom = input.cam.scale / input.fitScale;
  for (const a of visibleArtists(input)) {
    const p = toScreen(input.cam, input.view, a.x, a.y);
    const dist = Math.hypot(p.sx - sx, p.sy - sy);
    const reach = Math.max(HIT_RADIUS_PX, lightRadius(a.weight, zoom));
    if (dist <= reach && (!best || dist < best.dist)) best = { key: a.key, dist };
  }
  if (best) return { kind: 'artist', key: best.key };
  let island: { name: string; ratio: number } | null = null;
  for (const g of input.genres) {
    const p = toScreen(input.cam, input.view, g.x, g.y);
    const ratio = Math.hypot(p.sx - sx, p.sy - sy) / (g.radius * input.cam.scale);
    if (ratio <= 1 && (!island || ratio < island.ratio)) island = { name: g.name, ratio };
  }
  return island ? { kind: 'genre', name: island.name } : null;
}
