// CLDR text for one site language (Story 18.4): the launch date, the chip
// date, the Lisbon time and country names, from Node's built-in ICU/CLDR, so
// no translator ever types a date or a country name.
//   node scripts/cldr.mjs <lang> <release_ms> [ISO2 ...]   -> JSON on stdout
//   node scripts/cldr.mjs --batch                          -> JSON stdin -> JSON stdout
import { readFileSync } from 'node:fs';

function normMinus(s) {
  return s.replace(/\u2212/g, '-');
}

function runBatch(req) {
  const lang = req.lang;
  const loc = lang === 'en' ? 'en-GB' : lang;
  const nfCache = new Map();
  const getNf = (opts) => {
    const key = JSON.stringify(opts);
    let nf = nfCache.get(key);
    if (!nf) {
      nf = new Intl.NumberFormat(loc, opts);
      nfCache.set(key, nf);
    }
    return nf;
  };
  const parts = getNf({}).formatToParts(1234.5);
  const decimalSep = parts.find((p) => p.type === 'decimal')?.value ?? '.';
  const groupSep = parts.find((p) => p.type === 'group')?.value ?? ',';

  let date = null;
  if (req.date_iso) {
    const d = new Date(`${req.date_iso}T00:00:00Z`);
    date = new Intl.DateTimeFormat(loc, {
      timeZone: 'UTC',
      day: 'numeric',
      month: 'long',
      year: 'numeric',
    }).format(d);
  }

  let territories = {};
  if (Array.isArray(req.territories) && req.territories.length > 0) {
    const names = new Intl.DisplayNames([loc], { type: 'region' });
    territories = Object.fromEntries(req.territories.map((i) => [i, names.of(i)]));
  }

  if ((req.numbers ?? []).length) {
    throw new Error('Choose numerical precision before localization; send canonical_numbers');
  }
  const numbers = [];
  // Precision is chosen once in Python, before localization. In particular,
  // Math.round and ICU's half-expand must not re-round a Python half-even tie.
  const literalNumber = (raw) => {
    const [whole, fraction] = raw.split('.');
    let integer = normMinus(getNf({ maximumFractionDigits: 0 }).format(BigInt(whole)));
    if (whole.startsWith('-') && BigInt(whole) === 0n) integer = '-' + integer;
    // Apply grouping and decimal separators only; fractional digits have already
    // been selected and rounded. No floating-point percentage division here.
    return integer + (fraction === undefined ? '' : decimalSep + fraction);
  };
  const shift = (raw, places) => {
    const negative = raw.startsWith('-');
    const [whole, fraction = ''] = raw.replace(/^-/, '').split('.');
    let digits = whole + fraction;
    let point = whole.length + places;
    if (point <= 0) { digits = '0'.repeat(1 - point) + digits; point = 1; }
    if (point >= digits.length) digits += '0'.repeat(point - digits.length);
    const integer = digits.slice(0, point).replace(/^0+(?=\d)/, '') || '0';
    const tail = digits.slice(point).replace(/0+$/, '');
    return (negative ? '-' : '') + integer + (tail ? '.' + tail : '');
  };
  const canonicalNumbers = (req.canonical_numbers ?? []).map((s) => {
    const m = /^(<|>)?\s*(-?[\d,.]+)(%| trillion| billion)?$/.exec(s);
    if (!m) throw new Error(`Invalid canonical number: ${s}`);
    const raw = m[2].replace(/,/g, '');
    const suffix = m[3] ?? '';
    const prefix = m[1] ? `${m[1]} ` : '';
    if (suffix === '%') {
      const parts = getNf({style: 'percent'}).formatToParts(1);
      const last = parts.findLastIndex(p => ['integer','group','decimal','fraction'].includes(p.type));
      const first = parts.findIndex(p => p.type === 'integer');
      return prefix + parts.slice(0, first).map(p=>p.value).join('') + literalNumber(raw) + parts.slice(last+1).map(p=>p.value).join('');
    }
    if (suffix === ' trillion' || suffix === ' billion') {
      const exponent = suffix === ' trillion' ? 12 : 9;
      const quantity = Number(raw) * 10**exponent;
      const parts = getNf({notation: 'compact', compactDisplay: 'long', maximumFractionDigits: 12}).formatToParts(Math.abs(quantity));
      const coefficient = Number(parts.filter(p=>['integer','decimal','fraction'].includes(p.type)).map(p=>p.type === 'decimal' ? '.' : p.value).join(''));
      const localPower = Math.round(Math.log10(Math.abs(quantity) / coefficient));
      const last = parts.findLastIndex(p => ['integer','group','decimal','fraction'].includes(p.type));
      return prefix + literalNumber(shift(raw, exponent-localPower)) + parts.slice(last+1).map(p=>p.value).join('');
    }
    return prefix + literalNumber(raw);
  });

  const listSep = lang.split('-')[0] === 'ja' ? '、' : ', ';
  console.log(JSON.stringify({
    date,
    decimal_sep: decimalSep,
    group_sep: groupSep,
    list_sep: listSep,
    territories,
    numbers,
    canonical_numbers: canonicalNumbers,
  }));
}

if (process.argv[2] === '--batch') {
  runBatch(JSON.parse(readFileSync(0, 'utf8')));
} else {
  const [lang, msArg, ...isos] = process.argv.slice(2);
  const ms = Number(msArg);
  const loc = lang === 'en' ? 'en-GB' : lang;
  const tz = 'Europe/Lisbon';
  const d = new Date(ms);
  const fmt = (o) => new Intl.DateTimeFormat(loc, { timeZone: tz, ...o }).format(d);
  const names = new Intl.DisplayNames([loc], { type: 'region' });
  console.log(JSON.stringify({
    date: fmt({ day: 'numeric', month: 'long', year: 'numeric' }),
    chip: fmt({ day: 'numeric', month: 'long' }),
    lisbon: fmt({ hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }),
    utc: new Intl.DateTimeFormat(loc, { timeZone: 'UTC', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(d),
    countries: Object.fromEntries(isos.map((i) => [i, names.of(i)])),
  }));
}
