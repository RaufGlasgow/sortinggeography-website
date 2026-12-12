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

  const fmtOne = ({ v, unit = '', d = null, compact = false }) => {
    const isPct = unit.startsWith('%');
    const isUsd = unit === 'US$';
    const isDollarsPerPerson = unit === '$ a person' || unit === 'dollars a person';
    if (d !== null && d !== undefined) {
      if (isPct) {
        return normMinus(getNf({ style: 'percent', minimumFractionDigits: d, maximumFractionDigits: d }).format(v / 100));
      }
      if (compact || Math.abs(v) >= 1e12 || (Math.abs(v) >= 1e10 && isUsd)) {
        return normMinus(getNf({ notation: 'compact', compactDisplay: 'long', minimumFractionDigits: d, maximumFractionDigits: d }).format(v));
      }
      return normMinus(getNf({ minimumFractionDigits: d, maximumFractionDigits: d }).format(v));
    }
    if (isPct) {
      if (v === 0) return normMinus(getNf({ style: 'percent', maximumFractionDigits: 0 }).format(0));
      if (Math.abs(v) < 0.001) {
        const b = normMinus(getNf({ style: 'percent', minimumFractionDigits: 3, maximumFractionDigits: 3 }).format((v > 0 ? 0.001 : -0.001) / 100));
        return v > 0 ? `< ${b}` : `> ${b}`;
      }
      if (Math.abs(v) < 0.01) return normMinus(getNf({ style: 'percent', minimumFractionDigits: 3, maximumFractionDigits: 3 }).format(v / 100));
      if (Math.abs(v) < 0.1) return normMinus(getNf({ style: 'percent', minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(v / 100));
      return normMinus(getNf({ style: 'percent', minimumFractionDigits: 1, maximumFractionDigits: 1 }).format(v / 100));
    }
    if (Math.abs(v) >= 1e12) {
      return normMinus(getNf({ notation: 'compact', compactDisplay: 'long', minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(v));
    }
    if (Math.abs(v) >= 1e10 && isUsd) {
      return normMinus(getNf({ notation: 'compact', compactDisplay: 'long', minimumFractionDigits: 1, maximumFractionDigits: 1 }).format(v));
    }
    if (Number.isInteger(v) || Math.abs(v) >= 100) {
      return normMinus(getNf({ maximumFractionDigits: 0 }).format(Math.round(v)));
    }
    if (isDollarsPerPerson) {
      return normMinus(getNf({ minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(v));
    }
    if (Math.abs(v) > 0 && Math.abs(v) < 0.0001) {
      const b = normMinus(getNf({ minimumFractionDigits: 4, maximumFractionDigits: 4 }).format(v > 0 ? 0.0001 : -0.0001));
      return v > 0 ? `< ${b}` : `> ${b}`;
    }
    if (Math.abs(v) > 0 && Math.abs(v) < 0.01) {
      return normMinus(getNf({ minimumFractionDigits: 0, maximumFractionDigits: 4 }).format(v));
    }
    if (Math.abs(v) > 0 && Math.abs(v) < 0.1) {
      return normMinus(getNf({ minimumFractionDigits: 0, maximumFractionDigits: 3 }).format(v));
    }
    if (Math.abs(v) > 0 && Math.abs(v) < 1) {
      return normMinus(getNf({ minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(v));
    }
    return normMinus(getNf({ minimumFractionDigits: 1, maximumFractionDigits: 1 }).format(v));
  };

  const numbers = Array.isArray(req.numbers) ? req.numbers.map(fmtOne) : [];
  const listSep = lang.split('-')[0] === 'ja' ? '、' : ', ';
  console.log(JSON.stringify({
    date,
    decimal_sep: decimalSep,
    group_sep: groupSep,
    list_sep: listSep,
    territories,
    numbers,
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
