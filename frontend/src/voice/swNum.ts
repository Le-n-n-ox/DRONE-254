/** Swahili number words, ported from the original game. */
const ONES = [
  "sifuri",
  "moja",
  "mbili",
  "tatu",
  "nne",
  "tano",
  "sita",
  "saba",
  "nane",
  "tisa",
];

const TENS = [
  "",
  "kumi",
  "ishirini",
  "thelathini",
  "arobaini",
  "hamsini",
  "sitini",
  "sabini",
  "themanini",
  "tisini",
];

const word = (words: readonly string[], index: number): string => words[index] ?? "";

export function swNum(n: number): string {
  if (n < 10) return word(ONES, n);
  if (n < 100) {
    const tens = TENS[Math.floor(n / 10)] ?? "";
    const rest = n % 10;
    return rest ? `${tens} na ${word(ONES, rest)}` : tens;
  }
  if (n < 1000) {
    const hundreds = word(ONES, Math.floor(n / 100));
    const rest = n % 100;
    return rest ? `mia ${hundreds} na ${swNum(rest)}` : `mia ${hundreds}`;
  }
  return String(n);
}