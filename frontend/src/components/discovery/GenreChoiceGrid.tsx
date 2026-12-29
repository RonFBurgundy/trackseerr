import React, { memo } from 'react';
import { TapeDeckButton } from '@/components/ui';

export type GenreChoice = 'neutral' | 'liked' | 'hidden';

/** One tap likes, a second hides, a third clears. */
export function nextGenreChoice(choice: GenreChoice): GenreChoice {
  if (choice === 'neutral') return 'liked';
  if (choice === 'liked') return 'hidden';
  return 'neutral';
}

export interface GenreChoiceGridProps {
  /** Genres to offer, already ordered. */
  genres: readonly string[];
  liked: ReadonlySet<string>;
  hidden: ReadonlySet<string>;
  disabled?: boolean;
  /** Spoken names for the liked and hidden states; defaults to "liked" and "hidden". */
  labels?: { liked: string; hidden: string };
  onCycle: (genre: string) => void;
}

const choiceOf = (genre: string, liked: ReadonlySet<string>, hidden: ReadonlySet<string>): GenreChoice =>
  liked.has(genre) ? 'liked' : hidden.has(genre) ? 'hidden' : 'neutral';

/** Three-state genre chips: neutral, liked (engaged key), hidden (struck through, dimmed). */
export const GenreChoiceGrid: React.FC<GenreChoiceGridProps> = memo(function GenreChoiceGrid({
  genres,
  liked,
  hidden,
  disabled = false,
  labels,
  onCycle,
}) {
  return (
    <ul className="flex flex-wrap gap-2" aria-label="Genres">
      {genres.map((genre) => {
        const choice = choiceOf(genre, liked, hidden);
        return (
          <li key={genre}>
            <TapeDeckButton
              type="button"
              size="sm"
              active={choice === 'liked'}
              disabled={disabled}
              aria-label={`${genre}: ${
                choice === 'neutral' ? 'not chosen' : choice === 'liked' ? (labels?.liked ?? 'liked') : (labels?.hidden ?? 'hidden')
              }`}
              className={choice === 'hidden' ? 'line-through opacity-50' : ''}
              onClick={() => onCycle(genre)}
            >
              {genre}
            </TapeDeckButton>
          </li>
        );
      })}
    </ul>
  );
});
