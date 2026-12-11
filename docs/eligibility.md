# Eligibility: what you can apply to

Listings mix up three different questions. The `eligibility` stage keeps them apart and answers each from a person's profile.
Rules only: a model never overrides it. It runs **per feed**, only for a feed that has a [profile](feeds.md#a-profile), so two
feeds can give the same item different verdicts. Set the person's facts in `config/profiles/<name>.yaml` under `eligibility:`
(the stage's entry in [pipeline.yaml](configuration.md#stages) supplies defaults, and a feed's own `eligibility:` block
overrides both); every parameter is in the [stage reference](reference/stages/eligibility.md). "You" below means the person
the profile describes.

## Who you are: three axes

| Axis | Setting | Question it answers | Example |
|---|---|---|---|
| **Citizenship** | `citizenship` | Does the call require a nationality you don't have? | "EU citizens only" rules out a non-EU passport. |
| **Where you study** | `study_country` | Does it ask for enrolment at a university somewhere you are enrolled? | "Students at EU universities" and Erasmus+ include a non-EU citizen studying in an EU country. |
| **Where you may work or travel** | `work_countries`, `visa_free` | Would you need a permit to work there, or a visitor visa to go? | An internship in the Netherlands needs a work permit for a non-EU citizen; a summer school in France needs none. |

Plus your **year** (`year_of_study`, `program_years`, `graduation_year`), the **levels** you can apply for, an optional
list of **countries you accept onsite**, and the **exchange routes** your university offers.

## Step 1: items that are dropped

In this order, the first rule an item breaks drops it (and is counted in the log line `dropped N items: {...}`):

| Reason | Dropped when |
|---|---|
| `expired` | the deadline has passed (this applies to every source, including your own file) |
| `seniority` | the title matches `exclude_titles` (senior, staff, principal, director, postdoc ...) |
| `level` | the item states levels and none is one you can apply for (`levels`), e.g. PhD-only or school pupils |
| `citizenship` | it requires a nationality other than yours ("US citizens only"; "EU citizens only" for a non-EU passport) |
| `enrolment` | it requires enrolment in a country you are not enrolled in. Unknown `study_country` never excludes |
| `clearance` | it requires a security clearance |
| `work_authorization`, `sponsorship` | it demands an existing right to work, or refuses visa sponsorship, for somewhere you cannot work. **Only when `drop_no_sponsorship: true`**; otherwise these are kept and flagged (below) |
| `location` | `countries` is set, the item is onsite, and none of its countries is listed. Remote items skip this when `allow_remote` is true |
| `year_of_study` | it needs a later year than yours, or is for final-year students and you are not in your final year |
| `graduation_year` | it is a full-time graduate role for an earlier class, or accepts only other graduation years |

Items from sources listed in `keep_sources` (default: your `recurring` file) are **only ever dropped for being expired**:
you put them there on purpose. Where they conflict with your profile they get a `check_eligibility` verdict instead.

## Step 2: the verdict

Everything that survives gets exactly one verdict, written to `item.eligibility.verdict` and as a tag, with the reasons in
`item.eligibility.reasons`.

| Verdict | Meaning |
|---|---|
| `eligible` | Nothing found that stands in your way. |
| `needs_visa` | Possible, but you would need a work permit or a visitor visa. |
| `check_eligibility` | The wording is ambiguous or incomplete: read the call yourself. |

`check_eligibility` wins over `needs_visa`, which wins over `eligible`.

**What makes a verdict `needs_visa`**

- A work-type item (job, internship, research) onsite in a country outside `work_countries` that is not remote.
- A short-stay item (competition, summer school, event) onsite outside `visa_free`.
- A posting that says it will not sponsor a visa, or wants an existing right to work, where you cannot work (kept and
  tagged `no_sponsorship` when `drop_no_sponsorship: false`).
- If the text says visa or travel costs are covered, a reason says so; the verdict stays `needs_visa` because you still apply for the visa.

**What makes a verdict `check_eligibility`**

- The text says "EU students" or "European citizens" without saying whether it means citizenship or enrolment.
- A work-type item with no location at all: you may need a permit wherever it is.
- A route that goes through home universities (Erasmus+, ISEP) that **your** university is not listed as offering.
- A hand-written entry whose stated citizenship or enrolment conflicts with your profile.

**Reasons that do not change the verdict:** "open to all nationalities", "open to students enrolled in BG; you study in BG",
"you can apply through your university (isep)", "aimed at your nationality or region".

## Tags the stage adds

| Tag | Meaning |
|---|---|
| `eligible`, `needs_visa`, `check_eligibility` | the verdict |
| `for_you` | aimed at your nationality or region (a call for Georgians, for Eastern Partnership countries), or reachable through an exchange route you listed |
| `no_sponsorship` | refuses sponsorship or wants an existing right to work |
| `outside_region` | onsite outside your `region` |

Filter on them: `/feeds/<feed>/items?tag=eligible`, `/feeds/<feed>/items?kind=internship&tag=needs_visa&not_tag=outside_region`.

## Defaults for work rights

`work_countries` defaults from your citizenship: an EU citizen may work in the EU, the EEA (Iceland, Liechtenstein, Norway)
and Switzerland; anyone else only in their own country. A student from a non-EU country (say GE) studying in an EU country (say BG) whose student permit does not allow
work sets `work_countries: [GE]`. `visa_free` defaults to `work_countries`; list the countries you can visit without a visa
(for a GE passport: the Schengen area, the Western Balkans, Turkey, Armenia, Azerbaijan, Moldova, Ukraine) and check the
current rules before booking travel.

## Limits to keep in mind

- The wording is read with regular expressions. A call that phrases a requirement in an unusual way is not detected: it
  appears as `eligible`. Read the description of anything you intend to apply to; the original text is always in the item.
- Women-only, region-of-origin-only and similar restrictions that are not about nationality, enrolment or work rights are not modelled.
- The visa rules are *your* configuration, not legal advice. Confirm work and travel rights with the university's
  international office or the embassy before relying on them.

To see why an item has its verdict, open it: `/feeds/<feed>/items/<id>` shows the reasons, the text and the keys that were detected under
`eligibility`. To apply a changed profile to everything already collected: `scout process --all`.
