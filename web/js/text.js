// What the pages say, in two languages, and how they write money, dates and numbers.

const KYIV = "Europe/Kyiv";

const uk = {
  locale: "uk-UA",
  otherLanguage: "English",
  brand: "Каса",
  programme: "Незабаром",
  more: "Показати ще",
  nothingYet: "Поки що нічого немає. Зазирніть пізніше.",
  from: ({ price }) => `від ${price}`,
  saleOpens: ({ when }) => `Продаж відкриється ${when}`,
  loading: "Завантажуємо…",
  broken: "Щось пішло не так. Спробуйте за хвилину.",
  notFound: "Такої сторінки немає.",
  tooMany: "Забагато спроб. Зачекайте хвилину.",
  bankSilent: "Цей банк зараз не відповідає. Оберіть інший або спробуйте за хвилину.",
};

const en = {
  locale: "en-GB",
  otherLanguage: "Українською",
  brand: "Box office",
  programme: "Coming up",
  more: "Show more",
  nothingYet: "Nothing yet. Come back later.",
  from: ({ price }) => `from ${price}`,
  saleOpens: ({ when }) => `On sale from ${when}`,
  loading: "Loading…",
  broken: "Something went wrong. Try again in a minute.",
  notFound: "There is no such page.",
  tooMany: "Too many attempts. Wait a minute.",
  bankSilent: "This bank does not answer right now. Choose the other one, or try again in a minute.",
};

const TEXTS = { uk, en };
const KEPT = "language";

function chosen() {
  const asked = new URLSearchParams(location.search).get("lang");
  if (Object.hasOwn(TEXTS, asked)) localStorage.setItem(KEPT, asked);
  const kept = localStorage.getItem(KEPT);
  return Object.hasOwn(TEXTS, kept) ? kept : "uk";
}

export const language = chosen();
const texts = TEXTS[language];

export function useOtherLanguage() {
  localStorage.setItem(KEPT, language === "uk" ? "en" : "uk");
  const address = new URL(location.href);
  address.searchParams.delete("lang");
  if (address.href === location.href) location.reload();
  else location.replace(address);
}

export function say(key, values = {}) {
  const text = texts[key];
  if (text === undefined) throw new Error(`no text for ${key}`);
  return typeof text === "function" ? text(values) : text;
}

function plural(n, ...forms) {
  const rule = new Intl.PluralRules(texts.locale).select(n);
  if (forms.length === 2) return rule === "one" ? forms[0] : forms[1];
  return { one: forms[0], few: forms[1] }[rule] ?? forms[2];
}

function number(n) {
  return new Intl.NumberFormat(texts.locale).format(n);
}

export function money(kopiykas) {
  const digits = kopiykas % 100 ? 2 : 0;
  return new Intl.NumberFormat(texts.locale, {
    style: "currency",
    currency: "UAH",
    currencyDisplay: "narrowSymbol",
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(kopiykas / 100);
}

/** Times are those of the hall, wherever the visitor is. */
export function when(moment, parts) {
  return new Intl.DateTimeFormat(texts.locale, { timeZone: KYIV, ...parts })
    .format(new Date(moment))
    .replace(/\.$/, "");
}

export function dayAndTime(moment) {
  return when(moment, {
    weekday: "long",
    day: "numeric",
    month: "long",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function clock(seconds) {
  const left = Math.max(0, Math.ceil(seconds));
  const pad = (part) => String(part).padStart(2, "0");
  const [hours, minutes] = [Math.floor(left / 3600), Math.floor(left / 60) % 60];
  return hours
    ? `${hours}:${pad(minutes)}:${pad(left % 60)}`
    : `${minutes}:${pad(left % 60)}`;
}
