export function linkHost(value: string | undefined) {
  try {
    return value ? new URL(value).host : undefined;
  } catch {
    return undefined;
  }
}

export function linkTitle(value: string | undefined, fallback: string) {
  return linkHost(value) ?? fallback;
}
