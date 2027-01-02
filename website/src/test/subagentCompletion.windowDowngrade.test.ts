/**
 * An explicit window suffix on the pin or pick (`opus[1m]`) promises that
 * window, checked against the SERVED id's registry row — never its spelling
 * (`claude-opus-5-5` without a suffix is the 1M row). The rows are ONE table
 * shared with pytest (test/fixtures/window_downgrade_cases.json, consumed by
 * test/test_subagent_model_downgrade_note.py); backend "claude" rows run the
 * claude family-only branch, "" rows the general path.
 */
import { describe, it, expect } from "vitest";
import table from "../../../test/fixtures/window_downgrade_cases.json";
import { isModelDowngrade } from "../lib/subagentCompletion";

type Case = {
  name: string;
  requested: string;
  picked: string;
  served: string;
  backend: string;
  downgrade: boolean;
};

const cases = (table as unknown as { cases: Case[] }).cases;

describe("the shared window-downgrade table (test/fixtures/window_downgrade_cases.json)", () => {
  for (const c of cases) {
    it(`${c.name}`, () => {
      expect(isModelDowngrade(c.requested, c.served, c.picked, c.backend)).toBe(
        c.downgrade,
      );
    });
  }

  it("the answer with the suffix is the bare form's answer or a note", () => {
    // Only a bare pin/pick drops its suffix; a versioned one keeps it.
    const bare = (s: string) => {
      const stripped = s
        .trim()
        .toLowerCase()
        .replace(/\[\w+\]$/, "");
      return ["", "opus", "sonnet"].includes(stripped) ? stripped : s;
    };
    for (const c of cases) {
      const withSuffix = isModelDowngrade(
        c.requested,
        c.served,
        c.picked,
        c.backend,
      );
      const withoutSuffix = isModelDowngrade(
        bare(c.requested),
        c.served,
        bare(c.picked),
        c.backend,
      );
      expect(withSuffix === withoutSuffix || withSuffix === true, c.name).toBe(
        true,
      );
    }
  });

  it("an id asked, picked and served as itself never gives a note", () => {
    for (const c of cases) {
      const id = c.served;
      expect(isModelDowngrade(id, id, id, ""), `general ${c.name}`).toBe(false);
      expect(isModelDowngrade(id, id, id, "claude"), `claude ${c.name}`).toBe(
        false,
      );
    }
  });
});
