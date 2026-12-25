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
  busy: "Зараз багато покупців. Пробуємо ще раз…",
  broken: "Щось пішло не так. Спробуйте за хвилину.",
  notFound: "Такої сторінки немає.",
  tooMany: "Забагато спроб. Зачекайте хвилину.",
  eventCancelled: "Подію скасовано. Гроші за квитки повертаються на ті самі картки.",
  saleClosed: "Продаж закрито.",
  opensIn: "До початку продажу",
  hall: "Схема зали. Стрілки ведуть від місця до місця, Enter обирає.",
  stage: "Сцена",
  hint: "Оберіть місця на схемі. Вона змінюється сама, щойно хтось щось купує.",
  seat: ({ section, row, seat }) => `${section}, ряд ${row}, місце ${seat}`,
  seatFree: "вільне",
  seatTaken: "зайняте",
  zones: "Ціни",
  zonesHint: "Або вкажіть, скільки, і ми підберемо місця поруч.",
  free: ({ n }) => `${number(n)} ${plural(n, "вільне", "вільні", "вільних")}`,
  fewer: ({ zone }) => `${zone}: менше`,
  moreOf: ({ zone }) => `${zone}: більше`,
  yours: "Ваш вибір",
  nothingChosen: "Ще нічого не обрано.",
  best: ({ zone, n }) => `${zone}, ${n} ${plural(n, "місце", "місця", "місць")}`,
  remove: ({ what }) => `Прибрати: ${what}`,
  fee: "Сервісний збір",
  total: "Разом",
  name: "Ім'я",
  email: "Пошта",
  emailHint: "Сюди прийдуть квитки.",
  hold: "Забронювати",
  holding: "Бронюємо…",
  atMost: ({ n }) => `Одному покупцеві — не більше ніж ${n} ${plural(n, "місце", "місця", "місць")}.`,
  gone: ({ what }) => `Щойно купили: ${what}. Оберіть інші місця.`,
  notSoMany: "Стільки місць поруч уже немає. Спробуйте менше або іншу ціну.",
  checkFields: "Перевірте ім'я та пошту.",
  lineTitle: "Ви в черзі",
  ahead: ({ n }) => `${plural(n, "людина", "людини", "людей")} перед вами`,
  lineWait: ({ minutes }) => `Приблизно ${minutes} хв. Оновлювати сторінку не потрібно.`,
  lineSoon: "Ще кілька секунд. Оновлювати сторінку не потрібно.",
  placesLeft: ({ n }) => `Місць у продажу: ${number(n)}`,
  soldOut: "Усі місця продано. Якщо хтось не заплатить, вони з'являться знову.",
  inLineAgain: "Ваш час у залі минув, тож ви знову в черзі.",
  orderTitle: "Замовлення",
  yoursUntil: "Місця ваші ще",
  payWith: { liqpay: "Сплатити через LiqPay", monobank: "Сплатити через monobank" },
  opening: "Відкриваємо сторінку банку…",
  bankSilent: "Цей банк зараз не відповідає. Оберіть інший або спробуйте за хвилину.",
  cancel: "Скасувати замовлення",
  waitingForBank: "Чекаємо на відповідь банку",
  waitingHint: "Зазвичай це кілька секунд. Сторінку можна закрити: квитки прийдуть поштою.",
  declined: "Картку відхилено. Гроші не списано.",
  payAgain: "Не заплатили? Спробуйте ще раз:",
  paid: "Квитки ваші",
  paidHint: ({ email }) => `Ми надіслали їх на ${email}. Покажіть код на вході.`,
  download: "Завантажити квитки, PDF",
  expired: "Час на оплату минув, місця знову в продажу.",
  cancelled: "Замовлення скасовано.",
  refunded: "Гроші повернуто на картку, з якої платили.",
  backToEvent: "До зали",
  invitationTitle: "Ласкаво просимо",
  invitationHint: "Придумайте пароль: щонайменше 15 символів, краще кілька слів.",
  password: "Пароль",
  show: "Показати",
  save: "Зберегти пароль",
  invitationDone: "Пароль збережено. Тепер увійдіть і підключіть другий фактор.",
  invitationOld: "Запрошення застаріло або вже використане. Попросіть нове.",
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
  busy: "Many people are buying right now. Trying again…",
  broken: "Something went wrong. Try again in a minute.",
  notFound: "There is no such page.",
  tooMany: "Too many attempts. Wait a minute.",
  eventCancelled: "This event was cancelled. Money for tickets goes back to the same cards.",
  saleClosed: "The sale is over.",
  opensIn: "The sale starts in",
  hall: "Seat map. Arrow keys go from seat to seat, Enter chooses.",
  stage: "Stage",
  hint: "Choose seats on the map. It changes by itself when somebody buys.",
  seat: ({ section, row, seat }) => `${section}, row ${row}, seat ${seat}`,
  seatFree: "free",
  seatTaken: "taken",
  zones: "Prices",
  zonesHint: "Or say how many, and we find places side by side.",
  free: ({ n }) => `${number(n)} free`,
  fewer: ({ zone }) => `${zone}: fewer`,
  moreOf: ({ zone }) => `${zone}: more`,
  yours: "Your choice",
  nothingChosen: "Nothing chosen yet.",
  best: ({ zone, n }) => `${zone}, ${n} ${plural(n, "place", "places")}`,
  remove: ({ what }) => `Remove: ${what}`,
  fee: "Service fee",
  total: "Total",
  name: "Name",
  email: "Email",
  emailHint: "The tickets go here.",
  hold: "Hold these places",
  holding: "Holding…",
  atMost: ({ n }) => `One buyer can have at most ${n} ${plural(n, "place", "places")}.`,
  gone: ({ what }) => `Just taken: ${what}. Choose other seats.`,
  notSoMany: "There are not that many side by side. Try fewer, or another price.",
  checkFields: "Check the name and the email.",
  lineTitle: "You are in line",
  ahead: ({ n }) => `${plural(n, "person", "people")} ahead of you`,
  lineWait: ({ minutes }) => `About ${minutes} min. No need to reload the page.`,
  lineSoon: "A few more seconds. No need to reload the page.",
  placesLeft: ({ n }) => `Places on sale: ${number(n)}`,
  soldOut: "All places are sold. If somebody does not pay, they come back.",
  inLineAgain: "Your time in the hall was over, so you are in line again.",
  orderTitle: "Order",
  yoursUntil: "The places are yours for",
  payWith: { liqpay: "Pay with LiqPay", monobank: "Pay with monobank" },
  opening: "Opening the bank's page…",
  bankSilent: "This bank does not answer right now. Choose the other one, or try again in a minute.",
  cancel: "Cancel the order",
  waitingForBank: "Waiting for the bank",
  waitingHint: "This takes a few seconds. You can close the page: the tickets come by email.",
  declined: "The card was declined. No money was taken.",
  payAgain: "Did not pay? Try again:",
  paid: "The tickets are yours",
  paidHint: ({ email }) => `We sent them to ${email}. Show the code at the door.`,
  download: "Download tickets, PDF",
  expired: "The time to pay is over and the places are on sale again.",
  cancelled: "The order was cancelled.",
  refunded: "The money went back to the card that paid.",
  backToEvent: "Back to the hall",
  invitationTitle: "Welcome",
  invitationHint: "Choose a password: at least 15 characters, a few words are best.",
  password: "Password",
  show: "Show",
  save: "Save the password",
  invitationDone: "The password is saved. Now sign in and set up the second factor.",
  invitationOld: "The invitation has run out or was used. Ask for a new one.",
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
