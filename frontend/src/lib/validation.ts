import { useCallback, useState } from 'react';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
const HOST_RE = /^[a-zA-Z0-9._:\\[\]-]+$/;

export function validateRequired(value: string, label: string): string | null {
  if (!value || !value.trim()) {
    return `${label} is required.`;
  }
  return null;
}

export function validateMinLength(value: string, min: number, label: string): string | null {
  if (value.trim().length < min) {
    return `${label} must be at least ${min} characters.`;
  }
  return null;
}

export function validateEmail(value: string, label = 'Email address'): string | null {
  const trimmed = value.trim();
  if (!trimmed) return `${label} is required.`;
  if (!EMAIL_RE.test(trimmed)) return `Enter a valid ${label.toLowerCase()} (e.g. name@company.com).`;
  return null;
}

export function validateEmailList(value: string, label = 'Recipient email'): string | null {
  const trimmed = value.trim();
  if (!trimmed) return `Enter at least one ${label.toLowerCase()}.`;
  const parts = trimmed
    .split(/[,;]+/)
    .map(p => p.trim())
    .filter(Boolean);
  if (parts.length === 0) return `Enter at least one ${label.toLowerCase()}.`;
  const invalid = parts.find(p => !EMAIL_RE.test(p));
  if (invalid) return `"${invalid}" is not a valid email address.`;
  return null;
}

export function validatePassword(
  value: string,
  opts?: { minLength?: number; label?: string },
): string | null {
  const label = opts?.label ?? 'Password';
  if (!value) return `${label} is required.`;
  if (opts?.minLength && value.length < opts.minLength) {
    return `${label} must be at least ${opts.minLength} characters.`;
  }
  return null;
}

export function validatePort(
  value: string | number,
  opts?: { min?: number; max?: number; allowEmpty?: boolean; label?: string },
): string | null {
  const label = opts?.label ?? 'Port';
  const min = opts?.min ?? 1;
  const max = opts?.max ?? 65535;
  const raw = String(value ?? '').trim();
  if (!raw) {
    return opts?.allowEmpty ? null : `${label} is required.`;
  }
  const num = Number(raw);
  if (!Number.isInteger(num) || num < min || num > max) {
    return `${label} must be a whole number between ${min} and ${max}.`;
  }
  return null;
}

export function validateHost(
  value: string,
  opts?: { allowEmpty?: boolean; label?: string },
): string | null {
  const label = opts?.label ?? 'Host';
  const trimmed = value.trim();
  if (!trimmed) {
    return opts?.allowEmpty ? null : `${label} is required.`;
  }
  if (/\s/.test(trimmed) || !HOST_RE.test(trimmed)) {
    return `Enter a valid ${label.toLowerCase()} (no spaces or invalid characters).`;
  }
  return null;
}

export type FieldValidatorMap<T extends Record<string, unknown>> = {
  [K in keyof T]?: (value: T[K], all: T) => string | null;
};

export function validateFields<T extends Record<string, unknown>>(
  values: T,
  validators: FieldValidatorMap<T>,
): Partial<Record<keyof T, string>> {
  const next: Partial<Record<keyof T, string>> = {};
  for (const key of Object.keys(validators) as Array<keyof T>) {
    const fn = validators[key];
    if (!fn) continue;
    const msg = fn(values[key], values);
    if (msg) next[key] = msg;
  }
  return next;
}

/**
 * Reusable real-time inline validation hook:
 * - Validates on blur (marks field touched)
 * - Clears/revalidates on change once a field has been touched
 * - Validates all fields on submit and blocks invalid submissions
 */
export function useFormValidation<T extends Record<string, unknown>>(
  validators: FieldValidatorMap<T>,
) {
  const [errors, setErrors] = useState<Partial<Record<keyof T, string>>>({});
  const [touched, setTouched] = useState<Partial<Record<keyof T, boolean>>>({});

  const runField = useCallback(
    (field: keyof T, values: T) => {
      const fn = validators[field];
      const msg = fn ? fn(values[field], values) : null;
      setErrors(prev => {
        if (!msg && !prev[field]) return prev;
        if (prev[field] === msg) return prev;
        const copy = { ...prev };
        if (msg) copy[field] = msg;
        else delete copy[field];
        return copy;
      });
      return msg;
    },
    [validators],
  );

  const onBlurField = useCallback(
    (field: keyof T, values: T) => {
      setTouched(prev => (prev[field] ? prev : { ...prev, [field]: true }));
      return runField(field, values);
    },
    [runField],
  );

  const onChangeField = useCallback(
    (field: keyof T, values: T) => {
      if (touched[field] || errors[field]) {
        runField(field, values);
      }
    },
    [touched, errors, runField],
  );

  const validateAll = useCallback(
    (values: T): boolean => {
      const allTouched: Partial<Record<keyof T, boolean>> = {};
      for (const key of Object.keys(validators) as Array<keyof T>) {
        allTouched[key] = true;
      }
      setTouched(allTouched);
      const nextErrors = validateFields(values, validators);
      setErrors(nextErrors);
      return Object.keys(nextErrors).length === 0;
    },
    [validators],
  );

  const resetValidation = useCallback(() => {
    setErrors({});
    setTouched({});
  }, []);

  return {
    errors,
    touched,
    onBlurField,
    onChangeField,
    validateAll,
    resetValidation,
    setErrors,
  };
}
