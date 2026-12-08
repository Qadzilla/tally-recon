import { describe, expect, it } from "vitest";

import { isTyping, shortcutFor } from "./use-keys";

function press(key: string, target: EventTarget | null = document.body, mods: Partial<KeyboardEvent> = {}) {
  return shortcutFor({ key, target, metaKey: false, ctrlKey: false, altKey: false, ...mods });
}

describe("shortcuts", () => {
  it("fires for a plain key on the page", () => {
    expect(press("j")).toBe("j");
  });

  it("never fires while typing in a field", () => {
    for (const tag of ["input", "textarea", "select"]) {
      const el = document.createElement(tag);
      expect(isTyping(el)).toBe(true);
      expect(press("a", el)).toBeNull();
    }
  });

  it("leaves modified keys to the browser", () => {
    expect(press("r", document.body, { metaKey: true })).toBeNull();
    expect(press("r", document.body, { ctrlKey: true })).toBeNull();
    expect(press("r", document.body, { altKey: true })).toBeNull();
  });
});
