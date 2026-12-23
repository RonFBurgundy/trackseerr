import type { Narrow, Schema } from './apiSchema';
/** Lidarr-style naming formats: shared types for the naming editor and preview API. */

export interface NamingFormats {
  /** Single folder below the library root, e.g. `{Artist CleanName}`. */
  artist_folder_format: string;
  /** '/'-separated path below the artist folder: album folder(s) then file name. */
  standard_track_format: string;
  /** Same as standard, used for releases with more than one disc. */
  multi_disc_track_format: string;
  /** Optional file-name override for compilation / Various Artists tracks ('' = use the track format). */
  compilation_track_format?: string;
}

export type RemixCredit = 'original' | 'remixer' | 'as_credited';
export type FeaturedArtists = 'in_title' | 'in_artist' | 'drop' | 'add_to_title';
export type TagDateSource = 'original' | 'edition';
export type Id3Version = '2.4' | '2.3';
export type TagGenreMode = 'off' | 'primary' | 'top3';
export type TagFeaturedArtists = 'same_as_files' | 'in_artist' | 'in_title' | 'primary_only';

/** Fields applied together when a preset is chosen (never the library root path). */
export interface NamingPreset extends NamingFormats {
  colon_replacement_format?: string;
  replace_illegal_characters?: boolean;
  rename_artist_folders?: boolean;
  remix_credit?: RemixCredit;
  featured_artists?: FeaturedArtists;
  compilation_artist_folder?: string;
}

export type NamingFormatKey = 'artist_folder_format' | 'standard_track_format' | 'multi_disc_track_format';

export type NamingPreviewKey = NamingFormatKey | 'compilation_track_format';

export type NamingFormatSample = Schema<'FormatSamplePreviewModel'>;

export type NamingFormatPreview = Narrow<Schema<'FormatPreviewModel'>, { samples: NamingFormatSample[]; warnings: string[] }>;

export type NamingPreviewResponse = Narrow<Schema<'PreviewResponseModel'>, { format_previews: Record<NamingPreviewKey, NamingFormatPreview> }>;

export interface NamingTokenHelp {
  token: string;
  description: string;
  example: string;
}

export interface NamingTokenGroup {
  group: string;
  tokens: NamingTokenHelp[];
}

export interface NamingSyntaxHelp {
  syntax: string;
  description: string;
  example: string;
}

export interface NamingPresetCatalog {
  presets: Record<string, NamingPreset>;
  descriptions: Record<string, string>;
  tokenHelp: NamingTokenGroup[];
  syntaxHelp: NamingSyntaxHelp[];
}

/** Settings that influence how a format renders and must be sent along with a preview request. */
export interface NamingPreviewContext {
  root_folder_path?: string;
  colon_replacement_format?: string;
  replace_illegal_characters?: boolean;
  rename_artist_folders?: boolean;
  remix_credit?: RemixCredit;
  featured_artists?: FeaturedArtists;
  compilation_artist_folder?: string;
}
