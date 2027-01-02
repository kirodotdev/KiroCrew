# On Windows a restore or an Import refuses a bundle that holds a name Windows cannot write as given

Summary: On Windows, `kirocrew restore` and the dashboard Import refuse a bundle holding a name Windows cannot write as given (a part with a character Win32 refuses, such as `:` or `?`, or a control character, ending in a dot or space, a device name, or two files differing only in case) and name it; the whole bundle is refused, and Linux and macOS are unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-14

## Decision

On Windows, `kirocrew restore` and the dashboard's Import (and its preview) refuse a bundle that holds a name Windows cannot write as given, and name it: a path part with `<`, `>`, `:`, `"`, `|`, `?`, `*` or a control character, a part that ends in a dot or a space, a device name such as `aux` or `aux.md`, or two files whose paths differ only in case as NTFS compares it (`Report.md` and `report.md`, but not `Maße.md` and `Masse.md`, which NTFS keeps apart); nothing is restored or imported, the whole bundle is refused even where the chosen components would not install that file, and Linux and macOS restore and import these names unchanged.

## Why

- Written as given, Windows puts the bytes of `notes:v2.md` in a stream of a file `notes` and leaves that file empty, writes one of two case-only spellings over the other, drops a trailing dot, and stops on `?` with a bare error; the Import's unzip renames such names without a word. Each one installs a different tree from the one the bundle holds.
- Renaming would break the references that name the file, and a partial restore would leave the bundle incomplete, so the bundle is refused whole and each name is reported, to be renamed where the bundle was made.
- The theme and crew member bundle imports already refuse a name Windows renames.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/52560#issuecomment-7709826389 -- the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/52560 -- the report, with the behaviour measured on Windows.
