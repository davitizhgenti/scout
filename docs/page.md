# The page

Three screens, made to be opened, answered and closed: **Digest**, **Paths** and **Profile**. They are plain HTML from the server
(`scout serve`), with [htmx](https://htmx.org) for the buttons; they work on a phone or a laptop and can be installed as
an app (on a phone, Share → Add to Home Screen; on a laptop, the install button in the address bar).

## Digest

The suggestions of this period (a day, half a week or a week, as your profile says), usually twelve. Each card shows the
organisation, the kind and where, then one line saying why it is there:

> **Quantitative Trader Intern**
> IMC · internship · NL
> For A quant trading internship for summer 2027 · needs a visa or permit · 12 days left · mentions 'market making'
> [Save] [Applied] [Good pick] [Not for me]

- **Save** keeps it; Scout reminds you before its deadline (see [notifiers](configuration.md#notifiers)).
- **Applied** is what Scout learns from most.
- **Good pick** and **Not for me** teach the ranker; *Not for me* hides the item.
- Every answer can be undone.

A card marked **stretch** is outside your goals on purpose (an adjacent field or a bigger reach); one marked **exploring**
is a pick the ranker is testing. When every card has an answer, the digest says **Done** and shows nothing else until the
next period. *I have seen enough* finishes it early; the cards you skipped count as passed over.

**Tracking**, folded under the digest, lists what you saved or applied to, with buttons for what came of it: *Interview*,
*Got it*, *Won*, *Rejected*. Outcomes teach the ranker the most.

Once a month the digest asks one question: did Scout help you make progress? The answers are kept as a plain record of
whether it is worth your time.

## Paths

For each goal with a playbook and a date: two or three paths of real opportunities, one per step, in deadline order, or
the one you follow. A step nothing fits yet is a gap. When an item on your path closes, is dismissed or rejects you, the
path is replanned around it and the screen says why. See [Paths](plans.md).

## Profile

- **Progress**: applications in the last 30 days and the year, interviews and offers, the median time to answer a
  suggestion (lower is better), and saved items whose deadline passed. Then, per goal, your weight next to the share of what
  you actually saved or applied to.
- **Goals**: add, change or remove them: a short name, your words, the kinds of opportunity that serve it, topics and
  words, a weight and a date. Each digest is balanced across them by weight.
- **Delivery**: how many suggestions per digest, how often, and how many stretch and exploration places.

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
