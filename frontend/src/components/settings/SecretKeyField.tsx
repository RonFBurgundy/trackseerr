import React, { useState } from 'react';
import { Eye, EyeOff, Trash2 } from 'lucide-react';
import { TapeDeckButton } from '@/components/ui';
import { inputClass, labelClass } from './formClasses';

/** A server-masked secret starts with a run of mask characters (e.g. "••••1234"). */
export const isMaskedKey = (value: string | null | undefined): boolean =>
  !!value && /^[*•●]+/.test(value);

export interface SecretDraft {
  serverValue: string;
  /** null = untouched: the server value (possibly masked) is shown and never sent back. */
  draft: string | null;
  setDraft: (next: string | null) => void;
  masked: boolean;
  value: string;
  configured: boolean;
}

/** Draft state for one masked secret setting. Send `draft` on save only when it is not null. */
export function useSecretDraft(serverValue: string | null | undefined): SecretDraft {
  const [draft, setDraft] = useState<string | null>(null);
  const server = serverValue ?? '';
  const value = draft ?? server;
  return {
    serverValue: server,
    draft,
    setDraft,
    masked: draft === null && isMaskedKey(server),
    value,
    configured: value.trim().length > 0,
  };
}

export interface SecretKeyFieldProps {
  id: string;
  name: string;
  label: string;
  placeholder: string;
  secret: SecretDraft;
  onRemove: () => void;
  children?: React.ReactNode;
}

/** Masked key input: clear-on-focus replace, restore-on-blur, show/hide, and a Remove key button. */
export const SecretKeyField: React.FC<SecretKeyFieldProps> = ({
  id,
  name,
  label,
  placeholder,
  secret,
  onRemove,
  children,
}) => {
  const [show, setShow] = useState<boolean>(false);
  return (
    <div>
      <label htmlFor={id} className={labelClass}>{label}</label>
      <div className="flex items-stretch gap-2">
        <input
          id={id}
          name={name}
          type={show ? 'text' : 'password'}
          autoComplete="off"
          spellCheck={false}
          value={secret.value}
          onChange={(e) => secret.setDraft(e.target.value)}
          onFocus={() => {
            // Replacing a masked key discards the whole masked value, including its visible tail.
            if (secret.masked) secret.setDraft('');
          }}
          onBlur={() => {
            // Left empty after focusing a masked key: keep the configured key unchanged.
            if (secret.draft === '' && isMaskedKey(secret.serverValue)) secret.setDraft(null);
          }}
          placeholder={placeholder}
          className={`${inputClass} font-mono`}
        />
        <TapeDeckButton
          type="button"
          size="sm"
          aria-label={show ? `Hide ${label}` : `Show ${label}`}
          title={show ? 'Hide key' : 'Show key'}
          onClick={() => setShow((v) => !v)}
          icon={show ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
        />
        {secret.serverValue.trim().length > 0 && (
          <TapeDeckButton
            type="button"
            size="sm"
            aria-label={`Remove ${label}`}
            title="Remove key"
            onClick={onRemove}
            icon={<Trash2 className="h-4 w-4" />}
          >
            Remove key
          </TapeDeckButton>
        )}
      </div>
      {children}
    </div>
  );
};
