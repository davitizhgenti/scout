# The page

Four screens: **Suggestions** (three lists), **Train**, **Paths** and **Profile**. They are plain HTML from the server (`scout serve`), with
[htmx](https://htmx.org) for the buttons, one stylesheet and a small script. One design adapts to every device (a phone, a
tablet, a desktop) and installs as an app (phone: Share → Add to Home Screen; desktop: the install button in the address
bar). The rules it is built to are in [Design](design.md).

## Suggestions

Three tables on one screen, one tab each: **Suggested**, **All** and **Saved**. Each is a live table, kept current while Scout
runs: new rows are announced ("3 new since you opened this. Show"), never inserted under your cursor. It is a table because
the job is choosing under deadlines, not browsing.

| Tab | Holds | Changes by itself |
|---|---|---|
| **Suggested** | what Scout thinks is worth your time, best first for your goals, down to a score floor | as new opportunities are collected and as the ranker learns from you |
| **All** | everything your feeds kept, open ones only, whatever its score, newest first (with its status) | as sources report things |
| **Saved** | what you track: saved, applied, interview; soonest deadline first, urgent ones in red | as deadlines pass: a row moves under **Closed**, where you can still record what came of it |

- **Columns:** the suggestion (and its organisation), kind, the goal it serves, whether you can apply, when it closes, its score.
- **Filters:** search, open / saved / applied / interview / hidden, kind, goal, can I apply, closes within, and the order
  (best for you, score, deadline, newest).
- **A row opens its detail:** the one-line reason it is here, the eligibility reasons, the description, where it was found, and
  the buttons: *Save*, *Applied*, *Good pick*, *Not for me* (and for what you are tracking, *Interview*, *Got it*, *Won*,
  *Rejected*). Every answer can be undone.
- **It ends.** Fifty rows at a time ("Show 50 more"); below a score floor the list says *You are caught up* and offers *Show
  everything*. A row marked **stretch** is outside your goals on purpose; one marked **exploring** is a pick the ranker is testing.
- **Keys** (an extra, never required): `j` `k` move, `s` save, `a` applied, `x` not for me, `u` undo, `Enter` opens the
  posting, `/` searches, `?` lists them.

How the page adapts: wide (1100px and up) shows the list and the detail side by side; medium slides the detail over the list;
narrow turns each row into two lines and the detail into its own view with a *List* button. Tap targets are 44px, nothing
needs hover, nothing scrolls sideways.

What the page shows is logged (once per item per half day) as what you were shown; items you never answered teach the ranker
as a quiet no. Once a month a banner asks one question: did Scout help you make progress?

## Train

One card at a time, like a swipe deck, for telling Scout what interests you and for choosing programmes to keep. Swipe right
(or the right arrow, or *Interested*) saves it to **Saved**; swipe left (left arrow, *Not interested*) hides it; *Skip* (space)
says nothing. It keeps coming until nothing is left worth asking about: it is the one deliberately endless screen, and you opt in
by opening it. It has no counters, streaks or badges, and the main lists still end.

The next card is the one Scout can learn most from, not the one it likes best: an item the ranker is unsure about, taken in
turn from each of your goals, with one card in four from outside them so it can find an interest you never wrote down, and never
two from one organisation in a row. Items you answered, and cards you were shown in the last week, are not asked again. An
*Interested* answer is a save (a strong positive); *Not interested* is a dismissal (a strong negative); a skipped card counts
as passed over, like any suggestion you ignore.

## Paths

For each goal with a playbook and a date: two or three paths of real opportunities, one per step, in deadline order, or
the one you follow. A step nothing fits yet is a gap. When an item on your path closes, is dismissed or rejects you, the
path is replanned around it and the screen says why. See [Paths](plans.md).

## Profile

- **Progress**: applications in the last 30 days and the year, interviews and offers, the median time to answer a
  suggestion (lower is better), and saved items whose deadline passed. Then, per goal, your weight next to the share of what
  you actually saved or applied to.
- **Goals**: add, change or remove them: a short name, your words, the kinds of opportunity that serve it, topics and
  words, a weight and a date. The list is balanced across them by weight.
- **Delivery**: how many featured places the list has, how often the API's digest starts, and how many stretch and exploration places.

Changes are checked like `scout check` checks a file, then saved to `personal/profiles/<name>.yaml` (gitignored); the
worker picks them up within a minute. Comments in that file are not kept when the page saves it. Feeds themselves are
edited as files, or through `PUT /feeds/{feed}` (see [Defining your interests](interests.md)).

## Signing in

With `auth: none` the page is open (one person, a private machine). With tokens, open `/login?token=<operator token>`
once on each device (`scout feed token --admin` prints it); it is kept in a cookie for a year.

## Safety

The page shows text scraped from the web, so it never trusts it: everything is escaped, links are checked to be `http(s)`
and open with `rel="noopener noreferrer"`, and a Content-Security-Policy (`default-src 'self'`) forbids anything not served
by Scout itself, including inline scripts and styles. htmx is vendored at a pinned version and checked by the tests.
Changes are only accepted from the page itself (htmx's `HX-Request` header, which another site cannot send without CORS,
which Scout does not enable). The page is not part of the JSON API.
