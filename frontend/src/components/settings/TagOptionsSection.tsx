import React, { useId } from 'react';
import { TactileSwitch } from '@/components/ui';
import type { MediaManagementSettings } from '@/types/models';
import type { Id3Version, TagDateSource, TagFeaturedArtists, TagGenreMode } from '@/types/naming';
import { AdvancedSetting } from './AdvancedSetting';
import { inputClass, labelClass } from './formClasses';
import { SettingHelp } from './SettingHelp';

const TAG_DATE_SOURCE_OPTIONS: readonly TagDateSource[] = ['original', 'edition'] as const;
const TAG_FEATURED_ARTISTS_OPTIONS: readonly TagFeaturedArtists[] = [
  'same_as_files',
  'in_artist',
  'in_title',
  'primary_only',
] as const;
const TAG_GENRE_OPTIONS: readonly TagGenreMode[] = ['off', 'primary', 'top3'] as const;
const ID3_VERSION_OPTIONS: readonly Id3Version[] = ['2.4', '2.3'] as const;

function isTagDateSource(val: string): val is TagDateSource {
  return (TAG_DATE_SOURCE_OPTIONS as readonly string[]).includes(val);
}

function isTagFeaturedArtists(val: string): val is TagFeaturedArtists {
  return (TAG_FEATURED_ARTISTS_OPTIONS as readonly string[]).includes(val);
}

function isTagGenreMode(val: string): val is TagGenreMode {
  return (TAG_GENRE_OPTIONS as readonly string[]).includes(val);
}

function isId3Version(val: string): val is Id3Version {
  return (ID3_VERSION_OPTIONS as readonly string[]).includes(val);
}

export interface TagOptionsSectionProps {
  settings: MediaManagementSettings | null;
  onChange: React.Dispatch<React.SetStateAction<MediaManagementSettings | null>>;
  showAdvanced: boolean;
}

/** Audio tag writing options shown under Audio Tagging when tag normalization is enabled. */
export const TagOptionsSection: React.FC<TagOptionsSectionProps> = React.memo(({ settings, onChange, showAdvanced }) => {
  const dateSourceId = useId();
  const featuredArtistsId = useId();
  const genreId = useId();
  const sortNamesId = useId();
  const selfHealRetagId = useId();
  const id3VersionId = useId();

  if (settings?.write_audio_tags === false) {
    return null;
  }

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <div>
          <label htmlFor={dateSourceId} className={labelClass}>
            Year tag
          </label>
          <select
            id={dateSourceId}
            name="tag_date_source"
            value={settings?.tag_date_source ?? 'original'}
            onChange={(e) => {
              const val = e.target.value;
              if (isTagDateSource(val)) {
                onChange((prev) => (prev ? { ...prev, tag_date_source: val } : null));
              }
            }}
            className={inputClass}
          >
            <option value="original">First release year</option>
            <option value="edition">Year of the edition you have</option>
          </select>
          <SettingHelp>
            The original release date is always saved too (ORIGINALDATE), so players that read it can show both.
          </SettingHelp>
        </div>

        <div>
          <label htmlFor={featuredArtistsId} className={labelClass}>
            Featured artists in tags
          </label>
          <select
            id={featuredArtistsId}
            name="tag_featured_artists"
            value={settings?.tag_featured_artists ?? 'same_as_files'}
            onChange={(e) => {
              const val = e.target.value;
              if (isTagFeaturedArtists(val)) {
                onChange((prev) => (prev ? { ...prev, tag_featured_artists: val } : null));
              }
            }}
            className={inputClass}
          >
            <option value="same_as_files">Same as file names</option>
            <option value="in_artist">Add to the artist: A feat. B</option>
            <option value="in_title">Add to the title: Song (feat. B)</option>
            <option value="primary_only">Main artist only</option>
          </select>
          <SettingHelp>
            Players such as Plex and Navidrome read the ARTIST tag. Adding to the title keeps one clean artist per song on iPods and car stereos.
          </SettingHelp>
        </div>

        <div>
          <label htmlFor={genreId} className={labelClass}>
            Genre tag
          </label>
          <select
            id={genreId}
            name="tag_genre"
            value={settings?.tag_genre ?? 'off'}
            onChange={(e) => {
              const val = e.target.value;
              if (isTagGenreMode(val)) {
                onChange((prev) => (prev ? { ...prev, tag_genre: val } : null));
              }
            }}
            className={inputClass}
          >
            <option value="off">Don&apos;t write a genre</option>
            <option value="primary">Main genre</option>
            <option value="top3">Up to three genres</option>
          </select>
          <SettingHelp>
            Genres come from the artist&apos;s MusicBrainz genres. Off leaves whatever genre a file already has.
          </SettingHelp>
        </div>

        <div>
          <div className="flex items-center justify-between gap-3 py-1">
            <label htmlFor={sortNamesId} className="text-xs font-mono text-neutral-300">
              Write sort tags
            </label>
            <TactileSwitch
              id={sortNamesId}
              name="tag_sort_names"
              checked={settings?.tag_sort_names ?? false}
              onChange={(val) => onChange((prev) => (prev ? { ...prev, tag_sort_names: val } : null))}
              ariaLabel="Write sort tags"
            />
          </div>
          <SettingHelp>
            Files The Smiths under S. Only names starting with The, A or An get a sort tag.
          </SettingHelp>
        </div>

        <div>
          <div className="flex items-center justify-between gap-3 py-1">
            <label htmlFor={selfHealRetagId} className="text-xs font-mono text-neutral-300">
              Let Self-Heal fix tags
            </label>
            <TactileSwitch
              id={selfHealRetagId}
              name="self_heal_retag"
              checked={settings?.self_heal_retag ?? true}
              onChange={(val) => onChange((prev) => (prev ? { ...prev, self_heal_retag: val } : null))}
              ariaLabel="Let Self-Heal fix tags"
            />
          </div>
          <SettingHelp>
            Once a week, Library Self-Heal writes tag fixes it is sure about: new tags, the featured-artist style, and capital letters. Files from a different edition are listed in Needs review instead.
          </SettingHelp>
        </div>

        <AdvancedSetting show={showAdvanced}>
          <div>
            <label htmlFor={id3VersionId} className={labelClass}>
              MP3 tag version
            </label>
            <select
              id={id3VersionId}
              name="id3_version"
              value={settings?.id3_version ?? '2.4'}
              onChange={(e) => {
                const val = e.target.value;
                if (isId3Version(val)) {
                  onChange((prev) => (prev ? { ...prev, id3_version: val } : null));
                }
              }}
              className={inputClass}
            >
              <option value="2.4">ID3v2.4 (recommended)</option>
              <option value="2.3">ID3v2.3 (older iPods, car stereos, Windows)</option>
            </select>
            <SettingHelp>Only affects MP3 files.</SettingHelp>
          </div>
        </AdvancedSetting>
      </div>

      <SettingHelp>
        Changes apply to new imports. Run Retag files on the Library page to update files you already have.
      </SettingHelp>
    </div>
  );
});

TagOptionsSection.displayName = 'TagOptionsSection';
