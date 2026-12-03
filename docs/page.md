# The web page

The engine serves a page at its own address, `http://<machine>:8480/` in the hostd installation, `http://127.0.0.1:8080/` with
`opp serve`. It has no login: **anyone who can reach the address can read it and change your interests**, so keep it on a home
network, a VPN or a tailnet (see [Hosting](hostd.md#the-network-boundary)). It is one file with no dependencies and no outside
requests, and it works on a phone.

It needs the API in open mode, `auth: none` in `pipeline.yaml` (or `OPP_AUTH=none`). With `auth: tokens` it says so and stops,
because it would have to send a token and it has none to send. For several readers who must not see each other's items, use
the [per-feed tokens](feeds.md#access) and your own client instead.

It has three tabs. The address records where you are (`#opportunities`, `#interests/quant-internships`, `#status`), so you can
bookmark or share a view.

## Opportunities

**Every feed's opportunities on one list, each opportunity once.** An item two feeds both keep appears one time, with both
feeds named on it.

Each card shows:

| | |
|---|---|
| **Title** | Click it (or *Details*) to expand. |
| **Organisation · place · kind** | As the source reported them; *remote* when the posting says so. |
| **Deadline** | "closes in 12 days (2026-11-27)", red within a week, amber within a month, "no deadline given" when none is stated. |
| **Verdict** | **You can apply**, **Check eligibility** or **Needs a visa or permit**, from your *person* (see [Eligibility](eligibility.md)). Hover for the reasons; they are also written under the title. |
| **Topics** | What it is about. |
| **Matched / Kept by** | Which of your interests let it in (for example *topic finance.quant*) and which feeds keep it, each with its score. |
| **new** and a coloured edge | First seen since your last visit to the page (kept in your browser only). |

### Filters and order

| Control | Does |
|---|---|
| Search | Titles, organisations and descriptions. |
| Kind, Topic, Deadline | Narrow the list. The topic list shows only topics that have items, with how many. |
| **Interests** chips | Show only what these feeds keep. Chips appear when you have more than one. |
| **Show** chips | Only items judged *You can apply*, *Check eligibility* or *Needs a visa or permit*. |
| Include dismissed and closed | Show what is normally hidden. |
| **Can apply first** (default) | What you can apply to first, then what needs checking, then what needs a visa; within each, the best match first. |
| Best match first | Purely by score, whatever the verdict. |
| Soonest deadline / Newest first | As they say. |

Filters are remembered in your browser. The list refreshes itself every two minutes while the page is open.

### Acting on an opportunity

| Button | Effect |
|---|---|
| **Open the posting ↗** | The original page, in a new tab. The engine only ever links to the posting. |
| **Save**, **I applied** | Marks it. Click again to clear. Both mean "keep this" to the ranker. |
| **Dismiss** | Hides it, with **Undo** in the toast. A dismissed item is a mild "less like this" to the ranker. Dismissed items return under *Include dismissed and closed*, with a **Restore** button. |
| **More like this**, **Less like this** | Teach the ranker: the words and organisations in this item count more or less. They change scores, not what gets in. |

Because this page spans feeds, **a button applies to every feed that keeps the item**. To label in one feed only, use its API
(`POST /feeds/{feed}/items/{id}/label`).

## Interests

On the left, your feeds: each with where it comes from (*from a file* or *made here*), how many items it keeps and has rejected,
and whether it has run yet. On the right, the editor. [Defining your interests](interests.md) walks through every field.

- **From a file**: shown read-only, with **Make an editable copy**.
- **Made here**: editable; **Save changes**, **Delete** (its marks are kept if you make it again).
- **The preview** is live. It runs the feed's real *match* and *eligibility* stages over the newest items without saving anything,
  and says how many it would keep, which interest let each in, what verdicts you would be told, why the rest were left out, and
  examples of both. It cannot show scores, and it does not count closeness to the description until the worker has encoded it.
- After **Create** or **Save changes** the page watches the feed and tells you when it is up to date (usually within a minute).
- A feed made here that stops validating (a topic was removed from the vocabulary, say) is listed in red with the reason.

If the server runs with `edit_interests: false`, every feed is read-only.

## Status

Whether things are working:

- **Your interests**: items kept and rejected per feed, and when each last ran.
- **Where the opportunities come from**: each source's last success, what its last run found or the error it hit, how many items it
  holds, and a red *returned nothing 3 times* flag when it has probably broken.
- **Background jobs**: processing, training (weekly) and backup (nightly), when they last ran and how it went.
- At the top, whether processing is current, how many opportunities are stored, whether the GPU or the CPU is in use and how it
  ranks (rules, or a learned model once it beats them).

## On the screen of a hostd machine

The installer also adds an app called **Opportunities** that opens this page full-screen in hostd's kiosk browser, so a screen
connected to the machine can show it from hostd's menu.

## What it never does

It does not use cookies or send your data anywhere but its own server. It builds every card from text nodes, never from markup, so
a posting cannot inject anything into it; links to postings are checked to be `http` or `https` first. An automated test drives
it in a real browser: list, filters, search, details, dismiss and undo, creating and deleting interests with a live preview.
