const configured = process.env.PATCHPLAN_TIMEZONE?.trim();
if (!configured || !/^[A-Za-z][A-Za-z0-9_+/-]*$/.test(configured)) {
  throw new Error('Set PATCHPLAN_TIMEZONE to an IANA time zone, for example Etc/UTC or America/New_York.');
}
export const timeZone = new Intl.DateTimeFormat('en', {timeZone:configured}).resolvedOptions().timeZone;
