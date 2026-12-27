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
export const MAX_ZOOM = 20;
/** Below this zoom (relative to fit) only owned lights and the strongest {@link TOP_LIGHTS} are drawn. */
export const DETAIL_ZOOM = 1.6;
/** Artist names show on every light above this zoom. */
export const NAMES_ZOOM = DETAIL_ZOOM;
export const TOP_LIGHTS = 150;
export const HIT_RADIUS_PX = 14;

const AMBER = '229, 160, 13';
const WHITE = '244, 241, 232';
/** Hotter white-gold "sodium" light for liked artists and genres. */
const HOT = '255, 214, 120';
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
  return buildSprites(false);
}

/** The hotter variant used for liked artists. */
export function buildHotGlowSprites(): HTMLCanvasElement[] {
  return buildSprites(true);
}

function buildSprites(hot: boolean): HTMLCanvasElement[] {
  return SPRITE_SIZES.map((size) => {
    const c = document.createElement('canvas');
    c.width = size;
    c.height = size;
    const g = c.getContext('2d');
    if (!g) return c;
    const half = size / 2;
    const grad = g.createRadialGradient(half, half, 0, half, half, half);
    if (hot) {
      grad.addColorStop(0, 'rgba(255, 246, 220, 1)');
      grad.addColorStop(0.12, `rgba(${HOT}, 1)`);
      grad.addColorStop(0.4, `rgba(${HOT}, 0.32)`);
      grad.addColorStop(1, `rgba(${HOT}, 0)`);
    } else {
      grad.addColorStop(0, 'rgba(255, 226, 150, 1)');
      grad.addColorStop(0.12, `rgba(${AMBER}, 0.95)`);
      grad.addColorStop(0.4, `rgba(${AMBER}, 0.22)`);
      grad.addColorStop(1, `rgba(${AMBER}, 0)`);
    }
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
  /** Hotter sprites for liked artists. */
  hotSprites: readonly HTMLCanvasElement[];
  /** Text size multiplier from Account > Display (1 = 100%). */
  textScale: number;
  /** Optional per-genre weights (keyed by genre name) used while scrubbing through time. */
  genreWeights?: ReadonlyMap<string, number>;
  /** Optional per-artist weights (keyed by artist key) used while scrubbing through time. */
  artistWeights?: ReadonlyMap<string, number>;
  /** True when rendering a historical month rather than the live window. */
  timeTravel?: boolean;
  /** Artist whose light or name is under a held pointer; drawn with a faint preview ring. */
  pressedKey?: string | null;
  /** Filled by drawMap with the label rects drawn this frame, so taps on names can be resolved. */
  labelsOut?: DrawnLabels;
}

function effectiveGenreWeight(input: DrawInput, g: TasteMapGenre): number {
  return input.genreWeights?.get(g.name) ?? g.weight;
}

function effectiveArtistWeight(input: DrawInput, a: TasteMapArtist): number {
  return input.artistWeights?.get(a.key) ?? a.weight;
}

export interface DrawnArtistLabel extends LabelRect {
  key: string;
}

export interface DrawnGenreLabel extends LabelRect {
  name: string;
}

export interface DrawnLabels {
  artists: DrawnArtistLabel[];
  genres: DrawnGenreLabel[];
}

export type PointerKind = 'mouse' | 'touch' | 'pen';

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

export interface LabelCandidate {
  key: string;
  x: number;
  y: number;
  w: number;
  h: number;
  priority: number;
}

export interface LabelRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

function rectsOverlap(a: LabelRect, b: LabelRect, pad: number): boolean {
  return (
    a.x - pad < b.x + b.w + pad &&
    a.x + a.w + pad > b.x - pad &&
    a.y - pad < b.y + b.h + pad &&
    a.y + a.h + pad > b.y - pad
  );
}

/** Greedy label placement: highest priority first, a label stays only if its (padded) rect clears every kept one. Candidates are centred on x, top at y. */
export function placeLabels(
  candidates: readonly LabelCandidate[],
  padding = 2,
  obstacles: readonly LabelRect[] = [],
): Set<string> {
  const kept = new Set<string>();
  const taken: LabelRect[] = [...obstacles];
  const ordered = candidates
    .map((c, i) => ({ c, i }))
    .sort((a, b) => (a.c.priority === b.c.priority ? a.i - b.i : b.c.priority > a.c.priority ? 1 : -1));
  for (const { c } of ordered) {
    const rect: LabelRect = { x: c.x - c.w / 2, y: c.y, w: c.w, h: c.h };
    if (taken.some((t) => rectsOverlap(rect, t, padding / 2))) continue;
    taken.push(rect);
    kept.add(c.key);
  }
  return kept;
}

/** Centre x that keeps a label of width w fully inside the view (4px margin), or null when it cannot fit. */
function clampLabelX(x: number, w: number, viewWidth: number): number | null {
  if (w + 8 > viewWidth) return null;
  return Math.min(Math.max(x, w / 2 + 4), viewWidth - w / 2 - 4);
}

function haloText(ctx: CanvasRenderingContext2D, text: string, x: number, y: number): void {
  ctx.lineJoin = 'round';
  ctx.lineWidth = 3;
  ctx.strokeStyle = 'rgba(8, 8, 8, 0.85)';
  ctx.strokeText(text, x, y);
  ctx.fillText(text, x, y);
}

const ANCHOR_MARGIN = 20;

/** True when a screen point is inside the view (with a small margin), so a label for it is worth drawing. */
function anchorOnScreen(sx: number, sy: number, view: MapViewport): boolean {
  return sx >= -ANCHOR_MARGIN && sx <= view.width + ANCHOR_MARGIN && sy >= -ANCHOR_MARGIN && sy <= view.height + ANCHOR_MARGIN;
}

interface GenreLabelItem {
  text: string;
  candidate: LabelCandidate;
  liked: boolean;
  weight: number;
}

function setGenreFont(ctx: CanvasRenderingContext2D, input: DrawInput): number {
  const px = Math.round(11 * input.textScale);
  ctx.font = `600 ${px}px ${MONO}`;
  if ('letterSpacing' in ctx) ctx.letterSpacing = '1.5px';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'top';
  return px;
}

function genreLabelItems(ctx: CanvasRenderingContext2D, input: DrawInput): GenreLabelItem[] {
  const px = setGenreFont(ctx, input);
  const items: GenreLabelItem[] = [];
  input.genres.forEach((g, i) => {
    const { sx, sy } = toScreen(input.cam, input.view, g.x, g.y);
    if (!anchorOnScreen(sx, sy, input.view)) return;
    const text = g.name.toUpperCase();
    const w = effectiveGenreWeight(input, g);
    const labelW = ctx.measureText(text).width;
    const x = clampLabelX(sx, labelW, input.view.width);
    if (x === null) return;
    items.push({ text, candidate: { key: String(i), x, y: sy - px / 2, w: labelW, h: px, priority: w + (g.liked ? 1 : 0) }, liked: g.liked, weight: w });
  });
  return items;
}

function drawGenreLabels(
  ctx: CanvasRenderingContext2D,
  input: DrawInput,
  items: readonly GenreLabelItem[],
  kept: ReadonlySet<string>,
): void {
  setGenreFont(ctx, input);
  const zoomedIn = input.cam.scale / input.fitScale >= NAMES_ZOOM;
  const baseAlpha = zoomedIn ? 0.8 : 1;
  for (const it of items) {
    if (!kept.has(it.candidate.key)) continue;
    const c = it.candidate;
    ctx.globalAlpha = input.timeTravel ? baseAlpha * (0.35 + 0.65 * it.weight) : baseAlpha;
    ctx.fillStyle = it.liked ? `rgba(${HOT}, 0.95)` : 'rgba(200, 200, 200, 0.85)';
    haloText(ctx, it.text, c.x, c.y);
  }
  ctx.globalAlpha = 1;
}

function rectOf(c: LabelCandidate): LabelRect {
  return { x: c.x - c.w / 2, y: c.y, w: c.w, h: c.h };
}

function drawHaze(ctx: CanvasRenderingContext2D, input: DrawInput): void {
  for (const g of input.genres) {
    const { sx, sy } = toScreen(input.cam, input.view, g.x, g.y);
    const w = effectiveGenreWeight(input, g);
    const r = (input.timeTravel ? g.radius * (0.35 + 0.65 * w) : g.radius) * input.cam.scale;
    const dim = input.timeTravel ? 0.25 + 0.75 * w : 1;
    const picked = g.name === input.selectedGenre;
    ctx.beginPath();
    ctx.arc(sx, sy, r, 0, Math.PI * 2);
    if (g.liked) {
      ctx.fillStyle = `rgba(${HOT}, ${(picked ? 0.14 : 0.1) * dim})`;
    } else {
      ctx.fillStyle = `rgba(${AMBER}, ${(picked ? 0.08 : 0.04) * dim})`;
    }
    ctx.fill();
    if (g.liked || picked) {
      ctx.strokeStyle = g.liked ? `rgba(${HOT}, ${0.35 * dim})` : `rgba(${AMBER}, ${0.25 * dim})`;
      ctx.lineWidth = 1;
      ctx.stroke();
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
    const w = Math.max(0, Math.min(1, effectiveArtistWeight(input, a)));
    const { sx, sy } = toScreen(input.cam, input.view, a.x, a.y);
    const diameter = lightRadius(w, zoom) * 6 * (a.liked ? 1.25 : 1);
    const sprite = pickSprite(a.liked ? input.hotSprites : input.sprites, diameter * dpr);
    if (!sprite) continue;
    const normalAlpha = a.liked ? 0.6 + 0.4 * w : 0.3 + 0.7 * w;
    const travelAlpha = a.liked ? 0.22 + 0.78 * w : 0.12 + 0.88 * w;
    ctx.globalAlpha = input.timeTravel ? Math.min(travelAlpha, normalAlpha) : normalAlpha;
    ctx.drawImage(sprite, sx - diameter / 2, sy - diameter / 2, diameter, diameter);
  }
  ctx.globalAlpha = 1;
  ctx.globalCompositeOperation = 'source-over';
  for (const a of shown) {
    if (a.owned) continue;
    const w = effectiveArtistWeight(input, a);
    const { sx, sy } = toScreen(input.cam, input.view, a.x, a.y);
    ctx.beginPath();
    ctx.arc(sx, sy, (1 + w * 1.2) * 1.35, 0, Math.PI * 2);
    ctx.fillStyle = a.liked
      ? `rgba(${HOT}, ${input.timeTravel ? 0.3 + 0.65 * w : 0.95})`
      : `rgba(${WHITE}, ${input.timeTravel ? 0.2 + 0.75 * w : 0.55 + 0.4 * w})`;
    ctx.fill();
  }
}

interface NameEntry {
  a: TasteMapArtist;
  sx: number;
  sy: number;
  lx: number;
  ty: number;
  r: number;
  picked: boolean;
  first: boolean;
  candidate: LabelCandidate;
}

function setNamesFont(ctx: CanvasRenderingContext2D, input: DrawInput): number {
  const px = Math.round(12 * input.textScale);
  ctx.font = `500 ${px}px ${MONO}`;
  if ('letterSpacing' in ctx) ctx.letterSpacing = '0px';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'top';
  return px;
}

function nameEntries(ctx: CanvasRenderingContext2D, input: DrawInput, shown: readonly TasteMapArtist[]): NameEntry[] {
  const zoom = input.cam.scale / input.fitScale;
  const px = setNamesFont(ctx, input);
  const entries: NameEntry[] = [];
  for (const a of shown) {
    const picked = a.key === input.selectedKey;
    if (!picked && zoom < NAMES_ZOOM) continue;
    const { sx, sy } = toScreen(input.cam, input.view, a.x, a.y);
    if (!picked && !anchorOnScreen(sx, sy, input.view)) continue;
    const aw = effectiveArtistWeight(input, a);
    const r = lightRadius(aw, zoom);
    const ty = sy + r + 7;
    const w = ctx.measureText(a.name).width;
    const lx = clampLabelX(sx, w, input.view.width);
    if (lx === null && !picked) continue;
    const labelX = lx ?? sx;
    entries.push({
      a,
      sx,
      sy,
      lx: labelX,
      ty,
      r,
      picked,
      first: picked || a.owned || a.liked,
      candidate: {
        key: a.key,
        x: labelX,
        y: ty,
        w,
        h: px,
        priority: picked ? Infinity : (a.owned ? 2 + aw : aw) + (a.liked ? 1 : 0),
      },
    });
  }
  return entries;
}

function drawNames(ctx: CanvasRenderingContext2D, input: DrawInput, entries: readonly NameEntry[], kept: ReadonlySet<string>): void {
  setNamesFont(ctx, input);
  for (const e of entries) {
    if (e.picked) {
      ctx.beginPath();
      ctx.arc(e.sx, e.sy, e.r + 5, 0, Math.PI * 2);
      ctx.strokeStyle = `rgba(${AMBER}, 0.9)`;
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    if (!e.picked && !kept.has(e.a.key)) continue;
    ctx.fillStyle = `rgba(${WHITE}, ${e.picked ? 1 : 0.9})`;
    haloText(ctx, e.a.name, e.lx, e.ty);
  }
}

/** Faint selection ring on the light a held pointer is about to pick. */
function drawPressedRing(ctx: CanvasRenderingContext2D, input: DrawInput, shown: readonly TasteMapArtist[]): void {
  if (!input.pressedKey || input.pressedKey === input.selectedKey) return;
  const a = shown.find((x) => x.key === input.pressedKey);
  if (!a) return;
  const zoom = input.cam.scale / input.fitScale;
  const { sx, sy } = toScreen(input.cam, input.view, a.x, a.y);
  ctx.beginPath();
  ctx.arc(sx, sy, lightRadius(effectiveArtistWeight(input, a), zoom) + 5, 0, Math.PI * 2);
  ctx.strokeStyle = `rgba(${AMBER}, 0.54)`;
  ctx.lineWidth = 1;
  ctx.stroke();
}

/** Paint one frame. The canvas background and scan lines come from CSS, so this only draws the lights. */
export function drawMap(ctx: CanvasRenderingContext2D, input: DrawInput): void {
  const { width, height, dpr } = input.view;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.font = `500 ${Math.round(11 * input.textScale)}px ${MONO}`;
  if ('letterSpacing' in ctx) ctx.letterSpacing = '1.5px';
  drawHaze(ctx, input);
  const shown = visibleArtists(input);
  const byKey = new Map(shown.map((a) => [a.key, a] as const));
  drawLinks(ctx, input, byKey);
  drawLights(ctx, input, shown);
  const entries = nameEntries(ctx, input, shown);
  const firstEntries = entries.filter((e) => e.first);
  const keptFirst = placeLabels(firstEntries.map((e) => e.candidate));
  const firstRects = firstEntries.filter((e) => keptFirst.has(e.a.key)).map((e) => rectOf(e.candidate));
  const genreItems = genreLabelItems(ctx, input);
  const keptGenres = placeLabels(genreItems.map((it) => it.candidate), 2, firstRects);
  const genreRects = genreItems.filter((it) => keptGenres.has(it.candidate.key)).map((it) => rectOf(it.candidate));
  const restEntries = entries.filter((e) => !e.first);
  const keptRest = placeLabels(restEntries.map((e) => e.candidate), 2, [...firstRects, ...genreRects]);
  const keptNames = new Set<string>([...keptFirst, ...keptRest]);
  drawGenreLabels(ctx, input, genreItems, keptGenres);
  drawNames(ctx, input, entries, keptNames);
  drawPressedRing(ctx, input, shown);
  if (input.labelsOut) {
    input.labelsOut.artists = entries
      .filter((e) => e.picked || keptNames.has(e.a.key))
      .map((e) => ({ key: e.a.key, ...rectOf(e.candidate) }));
    input.labelsOut.genres = genreItems
      .filter((it) => keptGenres.has(it.candidate.key))
      .map((it) => ({ name: input.genres[Number(it.candidate.key)].name, ...rectOf(it.candidate) }));
  }
  if ('letterSpacing' in ctx) ctx.letterSpacing = '0px';
}

export type MapHit =
  | { kind: 'artist'; key: string }
  | { kind: 'genre'; name: string }
  | null;

const NAME_PAD_PX = 4;
const TOUCH_REACH_PX = 24;
const GENRE_PAD_PX = 6;

function insideRect(r: LabelRect, x: number, y: number, pad: number): boolean {
  return x >= r.x - pad && x <= r.x + r.w + pad && y >= r.y - pad && y <= r.y + r.h + pad;
}

/** What a tap at (sx, sy) landed on: a drawn artist name, else the nearest light within reach (larger for touch and pen), else a drawn genre label, else the island under the finger, else nothing. */
export function hitTest(input: DrawInput, sx: number, sy: number, pointer: PointerKind = 'mouse'): MapHit {
  const labels = input.labelsOut;
  const baseReach = pointer === 'mouse' ? HIT_RADIUS_PX : TOUCH_REACH_PX;
  let best: { key: string; dist: number } | null = null;
  const distByKey = new Map<string, number>();
  const zoom = input.cam.scale / input.fitScale;
  for (const a of visibleArtists(input)) {
    const p = toScreen(input.cam, input.view, a.x, a.y);
    const dist = Math.hypot(p.sx - sx, p.sy - sy);
    distByKey.set(a.key, dist);
    const reach = Math.max(baseReach, lightRadius(effectiveArtistWeight(input, a), zoom));
    if (dist <= reach && (!best || dist < best.dist)) best = { key: a.key, dist };
  }
  // Zoomed out, only genre names are drawn: a tap inside one selects the genre unless it lands directly on a light's dot.
  if (labels && zoom < NAMES_ZOOM) {
    const genre = labels.genres.find((l) => insideRect(l, sx, sy, GENRE_PAD_PX));
    if (genre) {
      const onDot = visibleArtists(input).some((a) => {
        const p = toScreen(input.cam, input.view, a.x, a.y);
        return Math.hypot(p.sx - sx, p.sy - sy) <= lightRadius(effectiveArtistWeight(input, a), zoom);
      });
      if (!onDot) return { kind: 'genre', name: genre.name };
    }
  }
  // A light within reach wins over any name; a name only counts when no light is near, and the overlapping name whose light is nearest wins.
  if (best) return { kind: 'artist', key: best.key };
  if (labels) {
    let nearestName: { key: string; dist: number } | null = null;
    for (const l of labels.artists) {
      if (!insideRect(l, sx, sy, NAME_PAD_PX)) continue;
      const dist = distByKey.get(l.key) ?? Number.POSITIVE_INFINITY;
      if (!nearestName || dist < nearestName.dist) nearestName = { key: l.key, dist };
    }
    if (nearestName) return { kind: 'artist', key: nearestName.key };
  }
  if (labels) {
    const genre = labels.genres.find((l) => insideRect(l, sx, sy, NAME_PAD_PX));
    if (genre) return { kind: 'genre', name: genre.name };
  }
  let island: { name: string; ratio: number } | null = null;
  for (const g of input.genres) {
    const p = toScreen(input.cam, input.view, g.x, g.y);
    const ratio = Math.hypot(p.sx - sx, p.sy - sy) / (g.radius * input.cam.scale);
    if (ratio <= 1 && (!island || ratio < island.ratio)) island = { name: g.name, ratio };
  }
  return island ? { kind: 'genre', name: island.name } : null;
}
