# Phase 11 content-fidelity records (slice 11-B)

Change-control records, not research results; AC-11-3 and AC-11-4 stay pending (Phase 11 design E11,
E12; slice 11-B; PD-99..PD-106; DI-174..DI-180). The DOCX are the Content Owner's: engineering edits none of them (D-16,
D-31). The inventory and the report hold no DOCX text beyond token values; register v2 holds only the table labels,
anchors and short contexts it locates by, carried over from register v1 (on main since Phase 7), and no other DOCX text
(D4-06).

| File | What it is | Reproduce |
|---|---|---|
| `source_fidelity_register_v2.json` | register v2 (format 2, PD-99): the R-18 register's 8 entries and 2 tables, located by label and anchor, never by index (former indices kept as `seen_at`); block pins keyed by register id and role; DI-105's two candidates, located and counted, never valued. It supersedes register v1 (`docs/evaluation/phase7/source_fidelity_register.json`), which stays byte-unchanged as a dated, hash-pinned record of main `1ca74df4` (SC-11B-20) | edited only when a source fact is established (Q-11 is open) |
| `source_fidelity_report_v2.json` | the source-fidelity check over the 12 tracked DOCX with register v2: every entry and pin, the candidates, and the `inventory` block (every count of the numeric inventory: statuses, forms, kinds, DI-105's numeric cells and text items apart, images, and the out-of-scope counts of bare integers, number words, fractions, superscript digits and list numbers). `"ac_11_3"` stays `"pending"`; `"ac_11_3_open"` lists what AC-11-3 still needs | `python scripts/check_source_fidelity.py --write docs/evaluation/phase11/source_fidelity_report_v2.json`; CI runs `--check` |
| `numeric_inventory_v1.json` | the numeric inventory (PD-100, PD-101): every in-scope numeric token of the 12 DOCX in document order, with its identity (kind, heading-trail hash, context hash, occurrence), form, value and derived status; in format 2 each displayed picture's PNG part and sha256 in document order (`pictures`) and, kept apart, each PNG part no picture displays (`unshown`; R75-03); and the append-only `changes` list | `python scripts/check_source_fidelity.py --write-inventory --authority <decision id>` after review only; CI runs `--require-inventory-current --base-ref FETCH_HEAD`, FETCH_HEAD being the pull request's base commit, the commit before a push to main, or main's tip on any other push (D4-01) |
| `media_text_facts_v1.json` | the reported caption facts of the 14 approved videos (subtitle stream, sidecar, `burned_in: not_verified`), read from the verifier inventory; reported, not checked by CI | written once at 11-B C3 |

## The numeric inventory

The token (PD-100) is an optional sign (`-`, `+` or U+2212, not after a word character or `)`), a number with or
without a leading zero (`.828`), with optional thousands separators and dotted parts or a decimal exponent (`1e-3`,
`1.2E+5`), then optionally `%`, ` percent`, ` per cent` or ` percentage point(s)`. A token is listed when it has a dot, a
thousands separator, an exponent or a percent expression, as its exact string, with form `decimal`, `percent`,
`thousands`, `dotted` (two or more dots: a version-like `5.0.1` and a footnote-glued `0.828.1` look alike and are both
listed whole) or `scientific`. A dot directly after a word character, a dot, an ellipsis, a closing bracket, `%`, a
closing quote, a closing `$` or an inline drawing is a full stop, and the digits after it are a bare integer: the 12 DOCX
hold 110 citation numbers glued after a sentence that way, and none of their leading-dot forms is a figure. A run set
raised or lowered (`w:vertAlign` superscript or subscript, a note mark or an exponent) is a token boundary, and its
digits are out (D4-04). Bare integers, number words, fractions, superscript digits, automatic list numbers and the
content of images are out; the report counts them. A struck or hidden run is read, and its stretch is marked in the
context, so striking or hiding a figure or a word beside it is drift (D4-02).

Measured by the checker's own reader at 11-B (P-3), after the lead's review of `b4ed56e`: 577 tokens over the 12 DOCX
(404 decimal, 145 percent, 23 thousands, 4 dotted, 1 scientific; 4 signed, 2 worded percents; 383 in body paragraphs,
194 in table cells), 277 PNG parts shown by 357 pictures; no PNG part is left that no picture displays. Before D4-04 the reader counted 582, as the plan's independent
`w:t` reader did under the same token: both read a superscript note mark as a plain digit, so five integers with a full
stop and a note mark were read as decimals and eight figures with a glued note mark as dotted tokens (now their
decimals). The plan reader's 454 decimals and 143 percent tokens were counted under the narrower patterns, which is why
they differ from the form counts here.

Status (PD-101) is derived, never hand-set: `registered_match` when the token is exactly the cell of a register number
entry or exactly a figure slot of a bound statement (a footnote glued after the statement's full stop ignored) and that
entry matches: equal to the registered value, with no primary page checked by this tool; `known_mismatch_candidate` in a
cell of DI-105's numeric candidate (the External Dice column); `unverified` otherwise. Today 10 tokens are
`registered_match`, 2 `known_mismatch_candidate` and 565 `unverified`: nearly every figure in the DOCX is unverified
(Q-11, DI-179), and "zero DOCX mismatches" over the 12 DOCX is not established.

What the gate catches (exit 8): a changed value, sign, unit or form of a listed token; a changed word in its paragraph or
cell; a swap, addition, deletion or verbatim move past another token; a move under another Heading 1-4; a changed
caption or neighbour of a table holding tokens (the nearest non-empty paragraph before and after it); a figure or word
struck or hidden; a changed, added, removed, reordered or no longer displayed image (each displayed picture's PNG part and sha256 in
document order, and apart from them each PNG part no picture displays, so a drawing removed or marked deleted while
its relationship and PNG part stay is drift: R75-03). Documents are paired by path: a renamed or moved DOCX is named on both sides as `document:<path>`, and every DOCX
both sides hold is still compared token by token (D4-07). A changed order of the DOCX is named `documents`. Each path has one
block and `counts.documents` is their number: a path listed twice (a stale copy before or after the real block) or another
count is a malformed inventory, exit 2, and `--write-inventory` leaves the file untouched (the lead's addendum E2). What it cannot see (stated in the file's `not_drift`, in PD-100 and in DI-179): an inserted paragraph
without a listed token (directly beside a table it is drift); a move past token-free paragraphs only, under the same
heading; a moved or swapped heading that is not in a Heading 1-4 style; a swap of captions that are neither the nearest
paragraph before nor after their tables; any change outside the token (the digits of a raised or lowered run included),
and the figures inside images; the written forms read as bare integers (a figure without its leading zero in a full-stop position, a number attached to letters
or a unit such as `5nm`, `10x` or `Q1`, a range's integer ends, a decimal comma, thousands separated by spaces, a caret
or superscript exponent) and a sign or approximation outside the token (an en or em dash as a minus, `+/-`, `~`, `<`,
`>`), which only the masked context carries (R75-01).

What the gate refuses (exit 2): a part whose content type is not main document, styles, settings, webSettings,
numbering, fontTable, fonts, theme, core or extended properties or PNG (so a header, footer, footnotes, endnotes,
comments, glossary, chart, SmartArt, embedded workbook or object, altChunk or another image type stops it, whether or not
it holds a digit), and a body element outside the reader's vocabulary (an equation, text box, AlternateContent, object,
altChunk, symbol, note reference, a drawing that is not a picture, a picture or table whose alt text holds a digit
(D4-03), or text holding a noncharacter, which the reader reserves for its marks). Any other fault reading the register,
the inventory, a report, a DOCX or git is exit 2 too, never the "differs" exit 1 of `--check` (D4-05), and so is a register whose number entry's `source_value` is not a plain decimal string, or whose absent phrase or bound statement has an empty, blank or non-string one (the lead's addendum E1); git lists the DOCX
once per run, NUL-separated, with a 120 s timeout (D4-08). R-18
reads headers and notes for terms and phrases, which needs no location; the inventory has no identity rule for a token
there, so it stops instead of passing it.

## Recording a correction (K6, K7)

A Content Owner correction at source changes the DOCX, so the inventory gate fails (exit 8) and names the identities that
changed, never their values or text. After review, the change is recorded with
`python scripts/check_source_fidelity.py --write-inventory --authority <decision id>` (for example `P2-12-D-16`): the
file is regenerated and one entry `{authority, identities, recorded}` is appended to `changes`, `recorded` being
the UTC date (the entries before R75-03 have none). CI compares the inventory with its
base's (D4-01): a pull request's base commit, on a push to `main` the commit before the push (none or all zeros: no
comparison, and the gate says so), on any other push `main`'s tip, so a branch behind `main` can fail, and the exit 8
message says to merge `main` first. The base's copy is read with `git cat-file blob <ref>:<path>`: `git show` without `--` let Git for Windows stat the argument as a working-tree path, which fails on a long repository path (the lead's addendum E3). An earlier `changes` entry edited or removed, an identity changed without a later entry
naming it, or an inventory present at the base and absent at head is exit 8. A base without an inventory passes with
"no base inventory at <ref>: append-only not checked" (the 11-B pull request itself). The authority id is checked for form
only: the author of a bad change could rewrite the inventory with any id, so review of the diff is the control.

**Format 2 (R75-03).** Format 1 held one image list per DOCX: the displayed pictures in document order, then the PNG
parts no picture displays, by name, with nothing between them. A drawing removed while its relationship and PNG part
stayed could leave that list unchanged: in a one-picture DOCX the part kept its row and its place, and the gate passed.
Format 2 keeps the two lists apart and compares each on its own (`<path>:picture:<part>`, `<path>:unshown:<part>`).
The inventory moved to format 2 in one regeneration under PD-101, dated 2026-12-05. That entry names:
- each format 1 row, as `<path>:media:<part>`;
- each displayed picture, as `<path>:picture:<part>` (no part is unshown today);
- the format version, note, definitions and `not_drift` it changed.

The counts do not change. A format 1 inventory is still read as a base (a pull request's base or an earlier head)
and compared. At head it is never current.
