import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, HelpCircle, Loader2, Wand2 } from 'lucide-react';
import { NamingHelpModal } from './NamingHelpModal';
import { getNamingPresets, previewNamingFormats } from '@/services/namingService';
import { TactileSwitch } from '@/components/ui';
import { AdvancedSetting } from '@/components/settings/AdvancedSetting';
import { SettingHelp } from '@/components/settings/SettingHelp';
import type {
  FeaturedArtists,
  NamingFormatKey,
  NamingFormatPreview,
  NamingFormats,
  NamingPreset,
  NamingPresetCatalog,
  NamingPreviewContext,
  NamingPreviewKey,
  RemixCredit,
} from '@/types/naming';

const REMIX_CREDIT_OPTIONS: readonly RemixCredit[] = ['original', 'remixer', 'as_credited'] as const;
const FEATURED_ARTISTS_OPTIONS: readonly FeaturedArtists[] = ['in_title', 'add_to_title', 'in_artist', 'drop'] as const;

function isRemixCredit(val: string): val is RemixCredit {
  return (REMIX_CREDIT_OPTIONS as readonly string[]).includes(val);
}

function isFeaturedArtists(val: string): val is FeaturedArtists {
  return (FEATURED_ARTISTS_OPTIONS as readonly string[]).includes(val);
}

interface FormatPreviewSamplesProps {
  preview?: NamingFormatPreview;
}

const FormatPreviewSamples: React.FC<FormatPreviewSamplesProps> = ({ preview }) => {
  if (!preview) return null;
  return (
    <div className="rounded-[3px] border border-[#1f1f1f] bg-[#0a0a0a] p-2.5 space-y-1.5">
      {preview.warnings.map((w) => (
        <div key={w} className="flex items-start gap-1.5 text-tiny text-amber-400 font-mono">
          <AlertTriangle className="h-3 w-3 mt-0.5 shrink-0" />
          <span>{w}</span>
        </div>
      ))}
      {preview.samples.map((s) => (
        <div key={s.sample_id} className="text-tiny font-mono leading-snug">
          <span className="text-neutral-500">{s.sample_name}</span>
          <div className="text-emerald-300 break-all">{s.output || '(empty)'}</div>
        </div>
      ))}
    </div>
  );
};

interface FieldSpec {
  key: NamingFormatKey;
  label: string;
  hint: string;
  hintMore?: string;
  advanced?: boolean;
  placeholder: string;
  tokens: string[];
}

const FIELDS: FieldSpec[] = [
  {
    key: 'artist_folder_format',
    label: 'Artist Folder Format',
    hint: 'One folder under the library root.',
    placeholder: '{Artist CleanName}',
    tokens: ['{Artist Name}', '{Artist CleanName}', '{ (Artist Disambiguation)}'],
  },
  {
    key: 'standard_track_format',
    label: 'Standard Track Format',
    hint: "Path below the artist folder: album folder(s) '/' file name.",
    hintMore: 'Used for single-disc releases.',
    placeholder: '{Album Title}{ - [{Album Type}]}{ (Release Year)}/{track:00} - {Track Title}',
    tokens: [
      '{Album Title}',
      '{Album CleanTitle}',
      '{ - [{Album Type}]}',
      '{Album Type}',
      '{ (Release Year)}',
      '{ [Album Disambiguation]}',
      '/',
      '{track:00}',
      '{medium:00}',
      '{medium:00}-{track:00}',
      '{Track Title}',
      '{Artist Name}',
      '{ [Quality Full]}',
    ],
  },
  {
    key: 'multi_disc_track_format',
    label: 'Multi Disc Track Format',
    hint: 'Same as above, used when the release has more than one disc.',
    advanced: true,
    placeholder:
      '{Album Title}{ - [{Album Type}]}{ (Release Year)}/Disc {medium:00}/{track:00} - {Track Title}',
    tokens: [
      '{Album Title}',
      '{ - [{Album Type}]}',
      '{Album Type}',
      '{ (Release Year)}',
      '/',
      'Disc {medium:00}',
      '{Medium Format} {medium:00}',
      '{medium:0}',
      '{track:00}',
      '{medium:00}-{track:00}',
      '{Track Title}',
    ],
  },
];

const INPUT_CLASS =
  'w-full bg-[#0d0d0d] border border-[#2a2a2a] rounded-[3px] px-3 py-2 text-sm text-white focus:outline-none focus:border-[#e5a00d] font-mono';
const LABEL_CLASS = 'block text-xs uppercase font-mono tracking-wider text-neutral-300 mb-1.5';
const PREVIEW_DEBOUNCE_MS = 300;

/** Fields a preset may set; deliberately excludes the library root so presets never move your library. */
function presetPatch(preset: NamingPreset): Partial<NamingPreset> {
  const patch: Partial<NamingPreset> = {
    artist_folder_format: preset.artist_folder_format,
    standard_track_format: preset.standard_track_format,
    multi_disc_track_format: preset.multi_disc_track_format,
    compilation_track_format: preset.compilation_track_format ?? '',
  };
  if (preset.colon_replacement_format !== undefined) patch.colon_replacement_format = preset.colon_replacement_format;
  if (preset.replace_illegal_characters !== undefined) patch.replace_illegal_characters = preset.replace_illegal_characters;
  if (preset.rename_artist_folders !== undefined) patch.rename_artist_folders = preset.rename_artist_folders;
  if (preset.remix_credit !== undefined) patch.remix_credit = preset.remix_credit;
  if (preset.featured_artists !== undefined) patch.featured_artists = preset.featured_artists;
  if (preset.compilation_artist_folder !== undefined) patch.compilation_artist_folder = preset.compilation_artist_folder;
  return patch;
}

/** The format preview does not depend on whether existing artist folders are renamed. */
function previewContext(context: NamingPreviewContext): NamingPreviewContext {
  const { rename_artist_folders: _ignored, ...rest } = context;
  void _ignored;
  return rest;
}

export interface NamingFormatsEditorProps {
  value: NamingFormats;
  /** Other settings that change how formats render (root path, colon replacement, clean names). */
  context?: NamingPreviewContext;
  onChange: (patch: Partial<NamingPreset>) => void;
  showAdvanced?: boolean;
  /** Optional extra compilation controls rendered directly under Compilation artist folder. */
  compilationExtras?: React.ReactNode;
}

/**
 * Lidarr-style naming editor: artist folder, standard track and multi-disc track formats with
 * token shortcuts, presets (Trackseerr / TRaSH Guides / Plex / ...) and a live, server-rendered
 * preview of each format against several sample inputs.
 */
export const NamingFormatsEditor: React.FC<NamingFormatsEditorProps> = ({
  value,
  context,
  onChange,
  showAdvanced = true,
  compilationExtras,
}) => {
  const [catalog, setCatalog] = useState<NamingPresetCatalog>({
    presets: {},
    descriptions: {},
    tokenHelp: [],
    syntaxHelp: [],
  });
  const [helpOpen, setHelpOpen] = useState(false);
  const [previews, setPreviews] = useState<Partial<Record<NamingPreviewKey, NamingFormatPreview>>>({});
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [isPreviewing, setIsPreviewing] = useState(false);
  const inputRefs = useRef<Partial<Record<NamingFormatKey, HTMLInputElement | null>>>({});
  const requestSeq = useRef(0);

  useEffect(() => {
    let cancelled = false;
    getNamingPresets()
      .then((c) => {
        if (!cancelled) setCatalog(c);
      })
      .catch(() => {
        /* presets are a convenience; the editor still works without them */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const contextKey = JSON.stringify(context ?? {});
  const compilation = value.compilation_track_format ?? '';

  useEffect(() => {
    const seq = ++requestSeq.current;
    const handle = window.setTimeout(() => {
      setIsPreviewing(true);
      previewNamingFormats(
        {
          artist_folder_format: value.artist_folder_format,
          standard_track_format: value.standard_track_format,
          multi_disc_track_format: value.multi_disc_track_format,
          compilation_track_format: compilation,
        },
        previewContext(JSON.parse(contextKey) as NamingPreviewContext)
      )
        .then((res) => {
          if (seq !== requestSeq.current) return; // a newer edit superseded this response
          setPreviews(res.format_previews);
          setPreviewError(null);
        })
        .catch((err) => {
          if (seq === requestSeq.current) setPreviewError(err instanceof Error ? err.message : 'Preview failed');
        })
        .finally(() => {
          if (seq === requestSeq.current) setIsPreviewing(false);
        });
    }, PREVIEW_DEBOUNCE_MS);
    return () => window.clearTimeout(handle);
  }, [
    value.artist_folder_format,
    value.standard_track_format,
    value.multi_disc_track_format,
    compilation,
    contextKey,
  ]);

  const activePreset = useMemo(
    () =>
      Object.entries(catalog.presets).find(
        ([, p]) =>
          p.artist_folder_format === value.artist_folder_format &&
          p.standard_track_format === value.standard_track_format &&
          p.multi_disc_track_format === value.multi_disc_track_format
      )?.[0] ?? null,
    [catalog.presets, value.artist_folder_format, value.standard_track_format, value.multi_disc_track_format]
  );

  const insertToken = useCallback(
    (key: NamingFormatKey, token: string) => {
      const input = inputRefs.current[key];
      const current = value[key] ?? '';
      const start = input?.selectionStart ?? current.length;
      const end = input?.selectionEnd ?? current.length;
      onChange({ [key]: current.slice(0, start) + token + current.slice(end) });
      const caret = start + token.length;
      window.requestAnimationFrame(() => {
        input?.focus();
        input?.setSelectionRange(caret, caret);
      });
    },
    [onChange, value]
  );

  return (
    <div className="space-y-5">
      <div>
        <div className="flex items-center gap-2 mb-2">
          <Wand2 className="h-3.5 w-3.5 text-[#e5a00d]" />
          <span className="text-xs uppercase font-mono tracking-wider text-neutral-300">Presets</span>
          <button
            type="button"
            onClick={() => setHelpOpen(true)}
            aria-label="Naming token help"
            title="Show accepted tokens and what they produce"
            className="ml-auto flex items-center gap-1 text-tiny font-mono text-neutral-400 hover:text-[#e5a00d]"
          >
            <HelpCircle className="h-4 w-4" />
            Tokens
          </button>
        </div>
        <div className="flex flex-wrap gap-2">
          {Object.entries(catalog.presets).map(([name, preset]) => (
            <button
              key={name}
              type="button"
              title={catalog.descriptions[name]}
              onClick={() => onChange(presetPatch(preset))}
              className={`text-tiny font-mono px-2.5 py-1 rounded-[3px] border transition-colors ${
                activePreset === name
                  ? 'border-[#e5a00d] text-[#e5a00d] bg-[#e5a00d]/10'
                  : 'border-[#2a2a2a] text-neutral-300 hover:border-[#e5a00d]/60'
              }`}
            >
              {name}
            </button>
          ))}
        </div>
        {activePreset && catalog.descriptions[activePreset] && (
          <p className="text-tiny text-neutral-500 font-mono mt-1.5">{catalog.descriptions[activePreset]}</p>
        )}
      </div>

      {FIELDS.map((field) => {
        const preview = previews[field.key];
        const block = (
          <div className="space-y-2">
            <div>
              <label htmlFor={`naming-${field.key}`} className={LABEL_CLASS}>
                {field.label}
              </label>
              <input
                id={`naming-${field.key}`}
                name={field.key}
                ref={(el) => {
                  inputRefs.current[field.key] = el;
                }}
                type="text"
                spellCheck={false}
                value={value[field.key] ?? ''}
                onChange={(e) => onChange({ [field.key]: e.target.value })}
                placeholder={field.placeholder}
                className={INPUT_CLASS}
              />
              <SettingHelp more={field.hintMore}>{field.hint}</SettingHelp>
              <div className="flex flex-wrap gap-1 mt-1.5">
                {field.tokens.map((token) => (
                  <button
                    key={token}
                    type="button"
                    onClick={() => insertToken(field.key, token)}
                    className="text-micro font-mono px-1.5 py-0.5 rounded-[3px] bg-[#161616] border border-[#2a2a2a] text-neutral-400 hover:text-white hover:border-[#e5a00d]/60"
                  >
                    {token}
                  </button>
                ))}
              </div>
            </div>

            <FormatPreviewSamples preview={preview} />
          </div>
        );

        if (field.advanced) {
          return (
            <AdvancedSetting key={field.key} show={showAdvanced}>
              {block}
            </AdvancedSetting>
          );
        }
        return <React.Fragment key={field.key}>{block}</React.Fragment>;
      })}

      <div className="pt-3 border-t border-[#1f1f1f] space-y-3">
        <h5 className="text-xs font-bold uppercase font-mono text-white">Compilations</h5>

        <div className="space-y-2">
          <div>
            <label htmlFor="naming-compilation_track_format" className={LABEL_CLASS}>
              Compilation File Name (optional)
            </label>
            <input
              id="naming-compilation_track_format"
              name="compilation_track_format"
              type="text"
              spellCheck={false}
              value={compilation}
              onChange={(e) => onChange({ compilation_track_format: e.target.value })}
              placeholder="{track:00} - {Track ArtistName} - {Track Title}"
              className={INPUT_CLASS}
            />
            <SettingHelp more="Leave empty to use the track formats above.">
              File name for Various Artists / compilation releases; &#123;Track ArtistName&#125; is each track&apos;s own artist.
            </SettingHelp>
          </div>

          <FormatPreviewSamples preview={previews.compilation_track_format} />
        </div>

        <AdvancedSetting show={showAdvanced}>
          <div>
            <label htmlFor="naming-compilation_artist_folder" className={LABEL_CLASS}>
              Compilation artist folder
            </label>
            <input
              id="naming-compilation_artist_folder"
              name="compilation_artist_folder"
              type="text"
              spellCheck={false}
              value={context?.compilation_artist_folder ?? 'Various Artists'}
              onChange={(e) => onChange({ compilation_artist_folder: e.target.value })}
              className={INPUT_CLASS}
            />
            <SettingHelp>
              Folder that holds Various Artists albums, e.g. Various Artists, VA or Compilations.
            </SettingHelp>
          </div>
        </AdvancedSetting>

        {compilationExtras}
      </div>

      <div>
        <label htmlFor="naming-remix_credit" className={LABEL_CLASS}>
          Remix credit
        </label>
        <select
          id="naming-remix_credit"
          name="remix_credit"
          value={context?.remix_credit ?? 'original'}
          onChange={(e) => {
            const val = e.target.value;
            if (isRemixCredit(val)) {
              onChange({ remix_credit: val });
            }
          }}
          className={INPUT_CLASS}
        >
          <option value="original">Original artist (remixer stays in the title)</option>
          <option value="remixer">Remixer</option>
          <option value="as_credited">As credited on MusicBrainz</option>
        </select>
        <SettingHelp>
          Who a remix is filed under in file names and the ARTIST tag.
        </SettingHelp>
      </div>

      <div>
        <label htmlFor="naming-featured_artists" className={LABEL_CLASS}>
          Featured artists
        </label>
        <select
          id="naming-featured_artists"
          name="featured_artists"
          value={context?.featured_artists ?? 'in_title'}
          onChange={(e) => {
            const val = e.target.value;
            if (isFeaturedArtists(val)) {
              onChange({ featured_artists: val });
            }
          }}
          className={INPUT_CLASS}
        >
          <option value="in_title">Leave the title as MusicBrainz has it</option>
          <option value="add_to_title">Add to the title: Song (feat. B)</option>
          <option value="in_artist">Add to the artist: A feat. B</option>
          <option value="drop">Leave out</option>
        </select>
        <SettingHelp>
          Where feat. credits go in file names. MusicBrainz rarely puts feat. in song titles, so the first choice usually leaves them out.
        </SettingHelp>
      </div>

      <AdvancedSetting show={showAdvanced}>
        <div className="flex items-start justify-between gap-4">
          <div>
            <span className={LABEL_CLASS}>Replace illegal characters</span>
            <SettingHelp more="Matches Lidarr's option of the same name.">
              On: ? becomes !, * becomes -, / and \ become +. Off: they&apos;re removed.
            </SettingHelp>
          </div>
          <TactileSwitch
            checked={context?.replace_illegal_characters ?? true}
            onChange={(val) => onChange({ replace_illegal_characters: val })}
            ariaLabel="Replace illegal characters"
            name="replace_illegal_characters"
          />
        </div>
      </AdvancedSetting>

      <AdvancedSetting show={showAdvanced}>
        <div className="flex items-start justify-between gap-4">
          <div>
            <span className={LABEL_CLASS}>Rename artist folders</span>
            <SettingHelp more="New artists use the format above. On: artist folders are renamed to match the format too.">
              Off (recommended): existing artist folders are kept, as Lidarr does; only album folders and file names are tidied.
            </SettingHelp>
          </div>
          <TactileSwitch
            checked={context?.rename_artist_folders ?? false}
            onChange={(val) => onChange({ rename_artist_folders: val })}
            ariaLabel="Rename artist folders"
            name="rename_artist_folders"
          />
        </div>
      </AdvancedSetting>

      <NamingHelpModal
        isOpen={helpOpen}
        onClose={() => setHelpOpen(false)}
        tokenHelp={catalog.tokenHelp}
        syntaxHelp={catalog.syntaxHelp}
      />

      <div className="flex items-center gap-2 text-tiny font-mono min-h-[1rem]">
        {isPreviewing && <Loader2 className="h-3 w-3 animate-spin text-neutral-500" />}
        {previewError && <span className="text-red-400">{previewError}</span>}
      </div>
    </div>
  );
};
