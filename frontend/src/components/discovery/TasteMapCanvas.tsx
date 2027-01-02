import React, { useCallback, useEffect, useMemo, useRef } from 'react';
import type { TasteMapArtist, TasteMapGenre, TasteMapLink } from '@/types/models';
import type { TasteMapSelection } from '@/hooks/useTasteMap';
import {
  buildGlowSprites,
  buildHotGlowSprites,
  clampCamera,
  drawMap,
  fitCamera,
  genreBounds,
  hitTest,
  islandCamera,
  overviewKeys,
  zoomAround,
  type DrawInput,
  type MapCamera,
  type DrawnLabels,
  type MapViewport,
  type PointerKind,
} from './tasteMapRender';
import { readUiScaleChoice, resolveUiScale } from '@/lib/uiScale';

const TAP_SLOP_PX = 6;
const TAP_MAX_MS = 500;
const TWEEN_MS = 280;

export interface TasteMapCanvasProps {
  genres: readonly TasteMapGenre[];
  artists: readonly TasteMapArtist[];
  links: readonly TasteMapLink[];
  selection: TasteMapSelection | null;
  onSelect: (selection: TasteMapSelection | null) => void;
  ariaLabel: string;
  genreWeights?: ReadonlyMap<string, number> | null;
  artistWeights?: ReadonlyMap<string, number> | null;
  timeTravel?: boolean;
}

interface PointerState {
  x: number;
  y: number;
}

interface TapState {
  x: number;
  y: number;
  at: number;
  moved: boolean;
}

function prefersReducedMotion(): boolean {
  return typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * The night-city canvas: genre islands as faint amber haze, owned artists as additive amber lights, artists to
 * discover as cool-white points. Pointer events drive pan, pinch and tap; frames are drawn on demand.
 * The camera lives in a ref so switching the time window keeps your place.
 */
export const TasteMapCanvas: React.FC<TasteMapCanvasProps> = ({
  genres,
  artists,
  links,
  selection,
  onSelect,
  ariaLabel,
  genreWeights = null,
  artistWeights = null,
  timeTravel = false,
}) => {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const spritesRef = useRef<HTMLCanvasElement[]>([]);
  const hotSpritesRef = useRef<HTMLCanvasElement[]>([]);
  const viewRef = useRef<MapViewport>({ width: 0, height: 0, dpr: 1 });
  const camRef = useRef<MapCamera | null>(null);
  const fitRef = useRef<number>(1);
  const movedRef = useRef<boolean>(false);
  const frameRef = useRef<number | null>(null);
  const tweenRef = useRef<number | null>(null);
  const blendFrameRef = useRef<number | null>(null);
  const lastBlendAtRef = useRef<number>(0);
  const curGenreWeightsRef = useRef<Map<string, number>>(new Map());
  const curArtistWeightsRef = useRef<Map<string, number>>(new Map());
  const targetGenreWeightsRef = useRef<ReadonlyMap<string, number> | null>(genreWeights);
  const targetArtistWeightsRef = useRef<ReadonlyMap<string, number> | null>(artistWeights);
  const timeTravelRef = useRef<boolean>(timeTravel);
  const genresRef = useRef(genres);
  const artistsRef = useRef(artists);
  targetGenreWeightsRef.current = genreWeights;
  targetArtistWeightsRef.current = artistWeights;
  timeTravelRef.current = timeTravel;
  genresRef.current = genres;
  artistsRef.current = artists;
  const pointersRef = useRef<Map<number, PointerState>>(new Map());
  const tapRef = useRef<TapState | null>(null);
  const pinchRef = useRef<number | null>(null);
  const labelsRef = useRef<DrawnLabels>({ artists: [], genres: [] });
  const pressedRef = useRef<string | null>(null);

  const bounds = useMemo(() => genreBounds(genres), [genres]);
  const overview = useMemo(() => overviewKeys(artists), [artists]);
  const selectedKey = selection?.kind === 'artist' ? selection.key : null;
  const selectedGenre = selection?.kind === 'genre' ? selection.name : null;

  const fittedRef = useRef<boolean>(false);
  const boundsRef = useRef(bounds);
  boundsRef.current = bounds;

  const buildInput = useCallback((): DrawInput | null => {
    const cam = camRef.current;
    if (!cam || viewRef.current.width === 0) return null;
    return {
      genres,
      artists,
      links,
      overview,
      selectedKey,
      selectedGenre,
      cam,
      fitScale: fitRef.current,
      view: viewRef.current,
      sprites: spritesRef.current,
      hotSprites: hotSpritesRef.current,
      textScale: resolveUiScale(readUiScaleChoice()),
      genreWeights: curGenreWeightsRef.current.size > 0 ? curGenreWeightsRef.current : undefined,
      artistWeights: curArtistWeightsRef.current.size > 0 ? curArtistWeightsRef.current : undefined,
      timeTravel: timeTravelRef.current,
      pressedKey: pressedRef.current,
      labelsOut: labelsRef.current,
    };
  }, [genres, artists, links, overview, selectedKey, selectedGenre]);
  const buildRef = useRef(buildInput);
  buildRef.current = buildInput;

  const schedule = useCallback((): void => {
    if (frameRef.current !== null) return;
    frameRef.current = window.requestAnimationFrame(() => {
      frameRef.current = null;
      const ctx = canvasRef.current?.getContext('2d');
      const input = buildRef.current();
      if (ctx && input) drawMap(ctx, input);
    });
  }, []);

  const applyCamera = useCallback(
    (next: MapCamera): void => {
      camRef.current = clampCamera(next, fitRef.current, boundsRef.current);
      schedule();
    },
    [schedule],
  );

  const tweenTo = useCallback(
    (target: MapCamera): void => {
      const from = camRef.current;
      if (tweenRef.current !== null) window.cancelAnimationFrame(tweenRef.current);
      tweenRef.current = null;
      if (!from || prefersReducedMotion()) {
        applyCamera(target);
        return;
      }
      const start = performance.now();
      const step = (now: number): void => {
        const t = Math.min((now - start) / TWEEN_MS, 1);
        const e = 1 - (1 - t) ** 3;
        applyCamera({
          cx: from.cx + (target.cx - from.cx) * e,
          cy: from.cy + (target.cy - from.cy) * e,
          scale: from.scale * (target.scale / from.scale) ** e,
        });
        tweenRef.current = t < 1 ? window.requestAnimationFrame(step) : null;
      };
      tweenRef.current = window.requestAnimationFrame(step);
    },
    [applyCamera],
  );

  // Size the backing store to the box (device-pixel aware) and keep the fit while the user has not moved the camera.
  useEffect(() => {
    const wrap = wrapRef.current;
    const canvas = canvasRef.current;
    if (!wrap || !canvas) return;
    spritesRef.current = buildGlowSprites();
    hotSpritesRef.current = buildHotGlowSprites();
    const measure = (): void => {
      const rect = wrap.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      viewRef.current = { width: Math.max(Math.floor(rect.width), 0), height: Math.max(Math.floor(rect.height), 0), dpr };
      canvas.width = Math.max(Math.floor(rect.width * dpr), 1);
      canvas.height = Math.max(Math.floor(rect.height * dpr), 1);
      const fit = fitCamera(boundsRef.current, viewRef.current);
      fitRef.current = fit.scale;
      if (!camRef.current || !movedRef.current) camRef.current = fit;
      schedule();
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(wrap);
    return () => {
      observer.disconnect();
      if (frameRef.current !== null) window.cancelAnimationFrame(frameRef.current);
      if (tweenRef.current !== null) window.cancelAnimationFrame(tweenRef.current);
      if (blendFrameRef.current !== null) window.cancelAnimationFrame(blendFrameRef.current);
      frameRef.current = null;
      tweenRef.current = null;
      blendFrameRef.current = null;
    };
  }, [schedule]);

  // Smoothly blend weights when scrubbing through timeline months; jump immediately under reduced motion.
  useEffect(() => {
    if (!genreWeights || !artistWeights) {
      if (blendFrameRef.current !== null) {
        window.cancelAnimationFrame(blendFrameRef.current);
        blendFrameRef.current = null;
      }
      if (curGenreWeightsRef.current.size > 0 || curArtistWeightsRef.current.size > 0) {
        curGenreWeightsRef.current.clear();
        curArtistWeightsRef.current.clear();
        schedule();
      }
      return;
    }
    if (prefersReducedMotion()) {
      if (blendFrameRef.current !== null) {
        window.cancelAnimationFrame(blendFrameRef.current);
        blendFrameRef.current = null;
      }
      curGenreWeightsRef.current = new Map(genreWeights);
      curArtistWeightsRef.current = new Map(artistWeights);
      schedule();
      return;
    }
    if (curGenreWeightsRef.current.size === 0 && curArtistWeightsRef.current.size === 0) {
      curGenreWeightsRef.current = new Map(genreWeights);
      curArtistWeightsRef.current = new Map(artistWeights);
      schedule();
      return;
    }
    if (curGenreWeightsRef.current.size === 0) {
      curGenreWeightsRef.current = new Map(genreWeights);
    }
    if (curArtistWeightsRef.current.size === 0) {
      curArtistWeightsRef.current = new Map(artistWeights);
    }
    if (blendFrameRef.current !== null) return;
    lastBlendAtRef.current = performance.now();
    const step = (now: number): void => {
      const dt = Math.min(Math.max((now - lastBlendAtRef.current) / 1000, 0), 0.05);
      lastBlendAtRef.current = now;
      const alpha = 1 - Math.exp(-dt * 16);
      const tGenres = targetGenreWeightsRef.current;
      const tArtists = targetArtistWeightsRef.current;
      if (!tGenres || !tArtists) {
        blendFrameRef.current = null;
        return;
      }
      let settled = true;
      for (const g of genresRef.current) {
        const target = tGenres.get(g.name) ?? 0;
        const cur = curGenreWeightsRef.current.get(g.name) ?? target;
        const next = Math.abs(target - cur) < 0.002 ? target : cur + (target - cur) * alpha;
        if (next !== target) settled = false;
        curGenreWeightsRef.current.set(g.name, next);
      }
      for (const a of artistsRef.current) {
        const target = tArtists.get(a.key) ?? 0;
        const cur = curArtistWeightsRef.current.get(a.key) ?? target;
        const next = Math.abs(target - cur) < 0.002 ? target : cur + (target - cur) * alpha;
        if (next !== target) settled = false;
        curArtistWeightsRef.current.set(a.key, next);
      }
      const ctx = canvasRef.current?.getContext('2d');
      const input = buildRef.current();
      if (ctx && input) drawMap(ctx, input);
      if (settled) {
        blendFrameRef.current = null;
      } else {
        blendFrameRef.current = window.requestAnimationFrame(step);
      }
    };
    blendFrameRef.current = window.requestAnimationFrame(step);
  }, [genreWeights, artistWeights, schedule]);

  // Reset any in-flight time-travel weights if the underlying map dataset changes outside time travel.
  useEffect(() => {
    if (timeTravelRef.current) return;
    if (blendFrameRef.current !== null) {
      window.cancelAnimationFrame(blendFrameRef.current);
      blendFrameRef.current = null;
    }
    curGenreWeightsRef.current.clear();
    curArtistWeightsRef.current.clear();
  }, [genres, artists]);

  // Every data or selection change redraws; the first non-empty layout also fits the camera to the islands.
  useEffect(() => {
    if (!fittedRef.current && genres.length > 0 && viewRef.current.width > 0) {
      const fit = fitCamera(bounds, viewRef.current);
      fitRef.current = fit.scale;
      camRef.current = fit;
      fittedRef.current = true;
    }
    schedule();
  }, [bounds, genres.length, buildInput, schedule]);

  // Wheel zoom needs a non-passive listener so the page does not scroll under the map.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (e: WheelEvent): void => {
      e.preventDefault();
      const cam = camRef.current;
      if (!cam) return;
      const rect = canvas.getBoundingClientRect();
      movedRef.current = true;
      applyCamera(zoomAround(cam, viewRef.current, e.clientX - rect.left, e.clientY - rect.top, Math.exp(-e.deltaY * 0.0015)));
    };
    canvas.addEventListener('wheel', onWheel, { passive: false });
    return () => canvas.removeEventListener('wheel', onWheel);
  }, [applyCamera]);

  const local = (e: React.PointerEvent<HTMLCanvasElement>): PointerState => {
    const rect = e.currentTarget.getBoundingClientRect();
    return { x: e.clientX - rect.left, y: e.clientY - rect.top };
  };

  const pointerKind = (e: React.PointerEvent<HTMLCanvasElement>): PointerKind =>
    e.pointerType === 'touch' || e.pointerType === 'pen' ? e.pointerType : 'mouse';

  const setPressed = (key: string | null): void => {
    if (pressedRef.current === key) return;
    pressedRef.current = key;
    schedule();
  };

  const onPointerDown = (e: React.PointerEvent<HTMLCanvasElement>): void => {
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // The pointer is already gone (touch lifted); the move and up handlers still work without capture.
    }
    const p = local(e);
    pointersRef.current.set(e.pointerId, p);
    if (tweenRef.current !== null) window.cancelAnimationFrame(tweenRef.current);
    tweenRef.current = null;
    if (pointersRef.current.size === 1) {
      tapRef.current = { x: p.x, y: p.y, at: performance.now(), moved: false };
      pinchRef.current = null;
      const input = buildRef.current();
      const hit = input ? hitTest(input, p.x, p.y, pointerKind(e)) : null;
      setPressed(hit?.kind === 'artist' ? hit.key : null);
    } else {
      setPressed(null);
      if (tapRef.current) tapRef.current.moved = true;
      const [a, b] = [...pointersRef.current.values()];
      pinchRef.current = Math.hypot(a.x - b.x, a.y - b.y);
    }
  };

  const hoverRef = useRef<{ x: number; y: number; canvas: HTMLCanvasElement } | null>(null);
  const hoverFrameRef = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (hoverFrameRef.current !== null) window.cancelAnimationFrame(hoverFrameRef.current);
    },
    [],
  );

  const onPointerMove = (e: React.PointerEvent<HTMLCanvasElement>): void => {
    const prev = pointersRef.current.get(e.pointerId);
    const cam = camRef.current;
    if (!prev && e.pointerType === 'mouse') {
      const canvas = e.currentTarget;
      const r = canvas.getBoundingClientRect();
      hoverRef.current = { x: e.clientX - r.left, y: e.clientY - r.top, canvas };
      if (hoverFrameRef.current === null) {
        hoverFrameRef.current = window.requestAnimationFrame(() => {
          hoverFrameRef.current = null;
          const pending = hoverRef.current;
          const input = buildRef.current();
          if (!pending || !input) return;
          const over = hitTest(input, pending.x, pending.y, 'mouse');
          pending.canvas.style.cursor = over ? 'pointer' : '';
        });
      }
      return;
    }
    if (!prev || !cam) return;
    const p = local(e);
    pointersRef.current.set(e.pointerId, p);
    const tap = tapRef.current;
    if (pointersRef.current.size >= 2) {
      const [a, b] = [...pointersRef.current.values()];
      const dist = Math.hypot(a.x - b.x, a.y - b.y);
      const last = pinchRef.current;
      pinchRef.current = dist;
      if (last && last > 0 && dist > 0) {
        movedRef.current = true;
        applyCamera(zoomAround(cam, viewRef.current, (a.x + b.x) / 2, (a.y + b.y) / 2, dist / last));
      }
      return;
    }
    if (tap && !tap.moved && Math.hypot(p.x - tap.x, p.y - tap.y) > TAP_SLOP_PX) tap.moved = true;
    if (tap?.moved) {
      setPressed(null);
      movedRef.current = true;
      applyCamera({ ...cam, cx: cam.cx - (p.x - prev.x) / cam.scale, cy: cam.cy - (p.y - prev.y) / cam.scale });
    }
  };

  const endPointer = (e: React.PointerEvent<HTMLCanvasElement>, cancelled: boolean): void => {
    const p = local(e);
    pointersRef.current.delete(e.pointerId);
    pinchRef.current = null;
    setPressed(null);
    const tap = tapRef.current;
    if (pointersRef.current.size > 0 || !tap) return;
    tapRef.current = null;
    if (cancelled || tap.moved || performance.now() - tap.at > TAP_MAX_MS) return;
    const input = buildRef.current();
    if (!input) return;
    const hit = hitTest(input, p.x, p.y, pointerKind(e));
    if (hit?.kind === 'genre') {
      const island = genres.find((g) => g.name === hit.name);
      if (island) {
        movedRef.current = true;
        tweenTo(islandCamera(island, viewRef.current, fitRef.current));
      }
    }
    onSelect(hit);
  };

  return (
    <div ref={wrapRef} className="absolute inset-0 overflow-hidden bg-[var(--bg-canvas)]">
      <canvas
        ref={canvasRef}
        role="img"
        aria-label={ariaLabel}
        className="absolute inset-0 h-full w-full cursor-grab touch-none active:cursor-grabbing"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={(e) => endPointer(e, false)}
        onPointerCancel={(e) => endPointer(e, true)}
        onLostPointerCapture={(e) => endPointer(e, true)}
      />
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0"
        style={{
          backgroundImage: 'repeating-linear-gradient(to bottom, rgb(var(--ink-ff) / 0.03) 0px, rgb(var(--ink-ff) / 0.03) 1px, transparent 1px, transparent 3px)',
        }}
      />
    </div>
  );
};
