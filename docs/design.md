# Design

The page follows the author's `style` guide (flat, quiet, one accent, hairlines, small radii, calm motion). This file is the
allow-list: a value that is not here does not belong in a component, and `tests/test_design.py` checks the stylesheet and the
templates against it.

## Principles

- **Flat.** Hairlines and spacing separate things. No shadows, gradients, glass or blur.
- **One design for every device.** The same components and tokens at every width; only the arrangement changes (wide:
  list and detail side by side; medium: the detail slides over the list; narrow: rows become two-line items and the detail is
  its own view). Tap targets are at least 44px, text at least 14px, nothing needs hover, nothing scrolls sideways. Keyboard
  shortcuts are an extra, never required.
- **Decide, don't scroll.** A table with filters, because the job is choosing under deadlines. The list is continuous (new
  rows are announced, never inserted under your cursor) and ends: below a score floor it says "You are caught up".
- **One deliberate exception to "it ends": Train.** It is an endless swipe deck because the person asked for one and because
  fast answers are what teach the ranker. It stays honest: it is a separate screen you open yourself, it has no counters,
  streaks, badges or sounds, it never interrupts, and it reports "Nothing left worth asking about" when it runs out. The
  Suggestions lists, which are what Scout shows by default, still end.
- **Calm.** Nothing moves that you did not move, except a change of state: 120ms colour changes, a 180ms slide. Reduced motion
  is honoured. Nothing blinks, nothing badges, nothing counts unread.
- **Plain words.** Real content in real words; the reason for each suggestion in one line.

## Tokens (the only values components may use)

| Group | Tokens |
|---|---|
| Colour (light, dark) | `--bg --surface --surface-2 --hover --line --line-strong --text --muted --accent --on-accent --ok --warn --bad --scrim` |
| Space | `--s1 4px  --s2 8px  --s3 12px  --s4 16px  --s5 24px  --s6 32px  --s7 48px` |
| Type | `--t12 --t14 --t16 --t20 --t28`; one family (Inter, else the system's), one mono; weights 300, 400, 500 |
| Radius | `--r0 0 (tables, dividers)  --r1 2px (inputs, buttons)  --r2 4px (panels)  --r3 8px (dialogs only)` |
| Motion | `--fast 120ms  --base 180ms` |
| Touch | `--tap 44px` |

Status colours (`--ok`, `--warn`, `--bad`) carry meaning only (can I apply). Contrast: text and muted text at least 4.5:1,
accent text at least 4.5:1, in both themes (tested).

## Breakpoints

`>= 1100px` wide, `700-1099px` medium, `< 700px` narrow.
