import { describe, expect, it } from "vitest";
import { PHRASES, phraseToPhonemes } from "./phrases";

describe("phraseToPhonemes", () => {
  it("adds silence at the beginning and end", () => {
    const phonemes = phraseToPhonemes("a");

    expect(phonemes[0]).toEqual({ p: "sil", start: 0, end: 150 });
    expect(phonemes.at(-1)).toEqual({
      p: "sil",
      start: 275,
      end: 525,
    });
  });

  it("uses the expected durations for short and long vowels", () => {
    const phonemes = phraseToPhonemes("a eː");

    expect(phonemes.map(({ p, end, start }) => [p, end - start])).toEqual([
      ["sil", 150],
      ["a", 125],
      ["eː", 170],
      ["sil", 250],
    ]);
  });

  it("uses the expected durations for consonants and aspirated consonants", () => {
    const phonemes = phraseToPhonemes("k tʰ dʱ");

    expect(phonemes.map(({ p, end, start }) => [p, end - start])).toEqual([
      ["sil", 150],
      ["k", 70],
      ["tʰ", 95],
      ["dʱ", 95],
      ["sil", 250],
    ]);
  });

  it("represents a word separator as a 90 ms pause", () => {
    const phonemes = phraseToPhonemes("k | t");

    expect(phonemes[2]).toEqual({ p: "sp", start: 220, end: 310 });
  });

  it("scales every duration with the playback rate", () => {
    const normal = phraseToPhonemes("aː k |");
    const doubleSpeed = phraseToPhonemes("aː k |", 2);
    const halfSpeed = phraseToPhonemes("aː k |", 0.5);

    expect(doubleSpeed.map(({ p, start, end }) => ({
      p,
      start: start * 2,
      end: end * 2,
    }))).toEqual(normal);

    expect(halfSpeed.map(({ p, start, end }) => ({
      p,
      start: start / 2,
      end: end / 2,
    }))).toEqual(normal);
  });

  it("clamps very slow rates to a minimum rate of 0.3", () => {
    const phonemes = phraseToPhonemes("a", 0.1);

    expect(phonemes[0].end).toBe(500);
    expect(phonemes[1].end - phonemes[1].start).toBeCloseTo(125 / 0.3);
  });

  it("keeps all phonemes contiguous", () => {
    const phonemes = phraseToPhonemes("m ʊ dʒʱ eː | bʱ aː ɾ ə t̪");

    for (let index = 1; index < phonemes.length; index += 1) {
      expect(phonemes[index].start).toBe(phonemes[index - 1].end);
    }
  });

  it("returns only the boundary silences for empty or whitespace-only input", () => {
    for (const input of ["", "   ", "\n\t  "]) {
      expect(phraseToPhonemes(input)).toEqual([
        { p: "sil", start: 0, end: 150 },
        { p: "sil", start: 150, end: 400 },
      ]);
    }
  });

  it("converts every built-in test phrase into valid contiguous phonemes", () => {
    expect(PHRASES.length).toBeGreaterThan(0);

    for (const phrase of PHRASES) {
      const phonemes = phraseToPhonemes(phrase.ipa);

      expect(phonemes.length, phrase.id).toBeGreaterThanOrEqual(2);
      expect(phonemes[0].p, phrase.id).toBe("sil");
      expect(phonemes.at(-1)?.p, phrase.id).toBe("sil");

      for (let index = 0; index < phonemes.length; index += 1) {
        const phoneme = phonemes[index];

        expect(Number.isFinite(phoneme.start), phrase.id).toBe(true);
        expect(Number.isFinite(phoneme.end), phrase.id).toBe(true);
        expect(phoneme.end, phrase.id).toBeGreaterThan(phoneme.start);

        if (index > 0) {
          expect(phoneme.start, phrase.id).toBe(phonemes[index - 1].end);
        }
      }
    }
  });
});
