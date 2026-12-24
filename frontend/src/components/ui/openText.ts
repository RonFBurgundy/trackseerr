/**
 * Applied to a row's text block while it is unfolded ("tap to read in full"). Column renderers often wrap their
 * text in `<span className="truncate">`; an inline span keeps `white-space: nowrap` even when its parent wraps, so
 * the text ran off the screen. This lets every nested truncating element wrap with its parent.
 */
export const OPEN_TEXT_CLASS =
  '[&_.truncate]:!whitespace-normal [&_.truncate]:!overflow-visible [&_.truncate]:![text-overflow:clip] [&_.truncate]:break-words';
