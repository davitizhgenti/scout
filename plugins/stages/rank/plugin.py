"""Score every active item for one feed, as a value model, and explain the score in `why`.

Social feeds score an item as a weighted sum of predicted actions. This one predicts the actions that matter for
your plans, and adds two facts that need no prediction:

    value = w_apply · P(apply) + w_save · P(save) − w_dismiss · P(dismiss) + w_urgency · urgency + w_eligibility · eligible

Before there are enough labels, the three probabilities come from the rules' `fit` (how well the item matches the
feed: relevance, keywords, goals, kind, trust, topic). Once trained, three small logistic regressions (one per action,
learned from this feed's labels and the digest items you passed over) replace them, but only after they beat the rules
on your most recent labels. The score is the value rescaled to 0-1.

This stage only scores. Which items make the list, in what order, and which places go to stretch and exploration
picks, is the rerank stage's job.
"""

from __future__ import annotations

import pickle
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, ClassVar, Literal

import numpy as np
from pydantic import BaseModel, Field

from scout.core.sdk import KINDS, Context, Item, Stage, covers, stage, to_iso, utcnow

from .logit import Logit

RULE_WEIGHTS = {"relevance": 0.30, "taxonomy": 0.20, "goal": 0.20, "kind": 0.10, "trust": 0.10, "topic": 0.10}
VALUE_WEIGHTS = {"apply": 1.0, "save": 0.4, "dismiss": 0.8, "urgency": 0.15, "eligibility": 0.1}
ELIGIBILITY_VALUE = {"eligible": 1.0, "check_eligibility": 0.5, "needs_visa": 0.3}
KIND_PRIOR = {"scholarship": 1.0, "research": 0.9, "competition": 0.8, "internship": 0.8,
              "summer_school": 0.8, "exchange": 0.7, "job": 0.6, "event": 0.5}
UNKNOWN_KIND_PRIOR = 0.5
TRUST = {"greenhouse": 1.0, "lever": 1.0, "ashby": 1.0, "recurring": 1.0, "codeforces": 1.0,
         "clist": 1.0, "ingest": 1.0, "mailbox": 0.7}
AGGREGATOR_TRUST = 0.4
TIER_WEIGHTS = {"A": 3.0, "B": 2.0, "C": 1.0, "negative": -3.0}
ORG_PRIOR = 2.0
TAXONOMY_CAP = 6.0
NUDGE_STEP, NUDGE_LIMIT = 0.1, 1.0
NO_DEADLINE_DAYS = 365
MODEL_FILE = "rank-value.pkl"

# What each label says about the three actions. Outcomes mean you applied, whatever came of it.
APPLIED = {"applied", "interview", "accepted", "won", "rejected"}
SAVED = {"saved", "up"} | APPLIED
DISMISSED = {"dismissed", "down"}
LABEL_WEIGHT = {"won": 5.0, "accepted": 5.0, "interview": 4.0, "applied": 3.0, "rejected": 3.0, "saved": 2.0,
                "up": 1.0, "down": 1.0, "dismissed": 1.0}
PASSED_OVER_WEIGHT = 0.5         # a digest item you never labelled: a quiet no
PASSED_OVER_AFTER = timedelta(days=7)
HEADS = ("apply", "save", "dismiss")

FEATURES = ["relevance", "relevance_bm25", "sim_liked_max", "sim_disliked_mean",
            "tier_A", "tier_B", "tier_C", "tier_negative", "org_prior", "trust", "sightings", "serves_goal",
            "days_to_deadline", "deadline_known", "remote", "country_known",
            "eligible", "needs_visa", "check_eligibility", "for_you"] + [f"kind_{k}" for k in KINDS]


def urgency(days: int | None) -> float:
    if days is None:
        return 0.1
    for limit, value in ((7, 1.0), (14, 0.7), (30, 0.4), (90, 0.2)):
        if days <= limit:
            return value
    return 0.1


def _norm_org(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _clip(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


@dataclass
class Taxonomy:
    tiers: dict[str, list[str]] = field(default_factory=dict)
    orgs: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._patterns = {
            tier: [(term, re.compile(rf"(?<![\w+#]){re.escape(term.lower())}(?![\w+#])")) for term in terms]
            for tier, terms in self.tiers.items()
        }
        self._orgs = [(org, _norm_org(org)) for org in self.orgs]

    def hits(self, text: str) -> dict[str, list[str]]:
        lowered = text.lower()
        return {tier: [term for term, p in patterns if p.search(lowered)]
                for tier, patterns in self._patterns.items()}

    def org(self, name: str | None) -> str | None:
        """The favoured org this item belongs to ('drweng' matches 'DRW')."""
        if not name:
            return None
        n = _norm_org(name)
        for org, key in self._orgs:
            if key and n and (n.startswith(key) or key.startswith(n)):
                return org
        return None


@dataclass
class Feedback:
    """Labels turned into what the rules need."""
    term_nudge: dict[str, float] = field(default_factory=dict)
    org_nudge: dict[str, float] = field(default_factory=dict)
    liked_ids: list[str] = field(default_factory=list)
    disliked_ids: list[str] = field(default_factory=list)
    liked_text: list[str] = field(default_factory=list)


def _match_text(item: Item) -> str:
    return f"{item.title}\n{item.org or ''}\n{item.description}"


def precision_at(k: int, scores: list[float], positive: list[bool]) -> float:
    order = sorted(range(len(scores)), key=lambda i: -scores[i])[:k]
    return sum(positive[i] for i in order) / len(order) if order else 0.0


def targets(labels: list[str]) -> dict[str, bool]:
    """What one item's label history (oldest first) says about each action."""
    last = labels[-1] if labels else None
    applied = any(lab in APPLIED for lab in labels)
    return {"apply": applied, "save": applied or any(lab in SAVED for lab in labels),
            "dismiss": last in DISMISSED and not applied}


@stage("rank")
class Rank(Stage):
    today: ClassVar[Callable[[], date]] = date.today

    class Params(BaseModel):
        model: Literal["auto", "rules", "learned"] = Field("auto", description="auto: the learned heads once promoted, else the rules; rules: never learn; learned: always use trained heads")
        weights: dict[str, float] = Field(RULE_WEIGHTS, description="Weight of each part of the rules' fit: relevance, taxonomy, goal, kind, trust, topic (goal and topic count only when the feed has goals or topics)")
        value_weights: dict[str, float] = Field(VALUE_WEIGHTS, description="The value model: apply, save and dismiss weigh the predicted actions (dismiss is subtracted), urgency and eligibility add facts")
        trust: dict[str, float] = Field(TRUST, description="Trust of each source plugin, 0-1; unlisted sources get aggregator_trust")
        aggregator_trust: float = Field(AGGREGATOR_TRUST, description="Trust of sources not listed in trust; each extra sighting adds 0.1")
        min_labels: int = Field(60, description="Labelled items needed before the heads are trained")
        min_per_class: int = Field(15, description="Items needed on each side of a head (saved and not, for the save head) before it is trained")
        test_weeks: int = Field(4, description="Most recent weeks of labels used as the time-split test set")
        top_k: int = Field(15, description="Precision is measured over the top K items of the test set")
        promote_margin: float = Field(0.05, description="How much better than the rules the learned top-K precision must be to be promoted")

    def __init__(self, params: Params):
        super().__init__(params)
        self._taxonomy: Taxonomy | None = None

    def taxonomy(self, ctx: Context) -> Taxonomy:
        """The feed's weighted keywords and favoured organisations (none outside a feed)."""
        if self._taxonomy is None:
            feed = ctx.feed
            self._taxonomy = (Taxonomy(tiers={t: list(w) for t, w in feed.keywords.items()}, orgs=list(feed.orgs))
                              if feed is not None else Taxonomy())
        return self._taxonomy

    # -- run --------------------------------------------------------------

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        today = type(self).today()
        batch = {i.id for i in items}
        pool = items + [i for i in ctx.pool(today) if i.id not in batch]     # feedback and urgency reach older items
        if not pool:
            return items
        taxonomy = self.taxonomy(ctx)
        feedback = self._feedback(ctx, taxonomy, {i.id: i for i in pool})
        features = self._features(pool, ctx, taxonomy, feedback, today)
        model = self._load_model(ctx)
        heads = self._predict(model, features) if model else {}
        live = bool(heads) and (self.params.model == "learned" or (self.params.model == "auto" and model["promoted"]))
        weights = self._rule_weights(ctx)
        for n, item in enumerate(pool):
            f = features[n]
            parts = self._rule_parts(item, f, ctx)
            fit = sum(weights[c] * v for c, v in parts.items()) / (sum(weights.values()) or 1.0)
            prior = {"apply": fit, "save": fit, "dismiss": 1.0 - fit}
            p = {h: float(heads[h][n]) if live and h in heads else prior[h] for h in HEADS}
            value, contributions = self.value(p, f, item)
            item.score = round(value, 4)
            item.why = {
                "value": contributions,
                "rules": {**{c: round(weights[c] * v, 4) for c, v in parts.items()}, "fit": round(fit, 4)},
                "scorer": "learned" if live else "rules",
                "terms": f["_terms"], "org_prior": f["_org"],
                "features": {k: round(v, 4) for k, v in f.items() if not k.startswith("_")},
            }
            if heads:
                item.why["learned"] = {h: round(float(heads[h][n]), 4) for h in heads}
            matched = ctx.notes.get(item.id, {}).get("match")
            if matched:
                item.why["match"] = matched
        return pool

    def value(self, p: dict[str, float], f: dict[str, Any], item: Item) -> tuple[float, dict[str, float]]:
        """The value of an item from its action probabilities and facts, rescaled to 0-1, and what each part added."""
        w = {**VALUE_WEIGHTS, **self.params.value_weights}
        days = None if not f["deadline_known"] else int(f["days_to_deadline"])
        verdict = item.eligibility.get("verdict") or next((t for t in ELIGIBILITY_VALUE if t in item.tags), None)
        parts = {"apply": w["apply"] * p["apply"], "save": w["save"] * p["save"], "dismiss": -w["dismiss"] * p["dismiss"],
                 "urgency": w["urgency"] * urgency(days),
                 "eligibility": w["eligibility"] * ELIGIBILITY_VALUE.get(verdict or "", 0.0)}
        low, high = -w["dismiss"], w["apply"] + w["save"] + w["urgency"] + w["eligibility"]
        value = (sum(parts.values()) - low) / ((high - low) or 1.0)
        return _clip(value, 0.0, 1.0), {k: round(v, 4) for k, v in parts.items()}

    def _rule_weights(self, ctx: Context) -> dict[str, float]:
        """The rules' weights for this feed: goal and topic count only when the feed has goals or topics."""
        w = {**RULE_WEIGHTS, **self.params.weights}
        if not (ctx.feed and ctx.feed.goals):
            w.pop("goal", None)
        if not (ctx.feed and ctx.feed.topics):
            w.pop("topic", None)
        return w

    def _rule_parts(self, item: Item, f: dict[str, Any], ctx: Context) -> dict[str, float]:
        parts = {"relevance": f["relevance"], "taxonomy": _clip(f["_taxonomy_raw"] / TAXONOMY_CAP, 0.0, 1.0),
                 "goal": f["serves_goal"], "kind": KIND_PRIOR.get(item.kind or "", UNKNOWN_KIND_PRIOR),
                 "trust": f["trust"]}
        if ctx.feed and ctx.feed.topics:
            parts["topic"] = 1.0 if any(covers(c, t) for c in ctx.feed.topics for t in item.topics) else 0.0
        return {c: v for c, v in parts.items() if c in self._rule_weights(ctx)}

    def _feedback(self, ctx: Context, taxonomy: Taxonomy, pool: dict[str, Item]) -> Feedback:
        labels = ctx.labels()
        if not labels:
            return Feedback()
        ids = {lab.item_id for lab in labels}
        known = {i.id: i for i in ctx.known_items(ids - set(pool))}
        known.update({k: v for k, v in pool.items() if k in ids})
        fb = Feedback()
        for lab in labels:          # every up/down nudges the keywords and the org, in order
            item = known.get(lab.item_id)
            if item is None or lab.label not in ("up", "down"):
                continue
            step = NUDGE_STEP if lab.label == "up" else -NUDGE_STEP
            for terms in taxonomy.hits(_match_text(item)).values():
                for term in terms:
                    fb.term_nudge[term] = _clip(fb.term_nudge.get(term, 0.0) + step, -NUDGE_LIMIT, NUDGE_LIMIT)
            if item.org:
                key = _norm_org(item.org)
                fb.org_nudge[key] = _clip(fb.org_nudge.get(key, 0.0) + step, -NUDGE_LIMIT, NUDGE_LIMIT)
        history: dict[str, list[str]] = {}
        for lab in labels:
            history.setdefault(lab.item_id, []).append(lab.label)
        for item_id, seq in history.items():
            if item_id not in known:
                continue
            t = targets(seq)
            if t["save"]:               # liked items join the relevance profile
                fb.liked_ids.append(item_id)
                fb.liked_text.append(f"{known[item_id].title} {known[item_id].description[:1000]}")
            elif t["dismiss"]:
                fb.disliked_ids.append(item_id)
        return fb

    def _features(self, pool: list[Item], ctx: Context, taxonomy: Taxonomy,
                  fb: Feedback, today: date) -> list[dict[str, Any]]:
        bm25 = self._bm25(pool, ctx, fb)
        sims = self._similarities(pool, ctx, fb)
        sources = ctx.store.sources_for(i.id for i in pool)
        out = []
        for n, item in enumerate(pool):
            hits = taxonomy.hits(_match_text(item))
            raw = sum((TIER_WEIGHTS[tier] + fb.term_nudge.get(term, 0.0))
                      for tier, terms in hits.items() for term in terms)
            org = taxonomy.org(item.org)
            if org:
                raw += ORG_PRIOR
            if item.org:
                raw += fb.org_nudge.get(_norm_org(item.org), 0.0)
            seen = set(sources.get(item.id, [])) | {s["source"] for s in item.sightings} | {item.source}
            days = (item.deadline - today).days if item.deadline else None
            profile_sim, liked_max, disliked_mean = sims[n] if sims else (None, 0.0, 0.0)
            if profile_sim is not None:
                relevance = 0.5 * profile_sim + 0.5 * liked_max if fb.liked_ids and liked_max else profile_sim
            else:
                relevance = bm25[n]
            out.append({
                "relevance": relevance, "relevance_bm25": bm25[n],
                "sim_liked_max": liked_max, "sim_disliked_mean": disliked_mean,
                **{f"tier_{t}": float(len(hits.get(t, []))) for t in TIER_WEIGHTS},
                "org_prior": 1.0 if org else 0.0,
                "trust": self._trust(seen),
                "sightings": float(len(seen)),
                "serves_goal": 1.0 if item.serves else 0.0,
                "days_to_deadline": float(min(days, NO_DEADLINE_DAYS)) if days is not None else float(NO_DEADLINE_DAYS),
                "deadline_known": 1.0 if days is not None else 0.0,
                "remote": 1.0 if item.remote else 0.0,
                "country_known": 1.0 if item.country else 0.0,
                **{tag: 1.0 if tag in item.tags else 0.0
                   for tag in ("eligible", "needs_visa", "check_eligibility", "for_you")},
                **{f"kind_{k}": 1.0 if item.kind == k else 0.0 for k in KINDS},
                "_taxonomy_raw": raw,
                "_terms": sorted({t for terms in hits.values() for t in terms}),
                "_org": org,
            })
        return out

    @staticmethod
    def _bm25(pool: list[Item], ctx: Context, fb: Feedback) -> list[float]:
        """BM25 of each item against the feed's description and the items you liked, from the full-text index,
        scaled so the best item scores 1."""
        scores = ctx.store.bm25(ctx.profile + " " + " ".join(fb.liked_text), [i.id for i in pool])
        top = max(scores.values(), default=0.0)
        return [scores.get(i.id, 0.0) / top if top > 0 else 0.0 for i in pool]

    @staticmethod
    def _similarities(pool: list[Item], ctx: Context, fb: Feedback) -> list[tuple[float | None, float, float]] | None:
        """(profile, max liked, mean disliked) cosine per item, rescaled to [0, 1]; None without vectors."""
        model = ctx.store.get_meta("embed.model")
        profile_n = (ctx.store.get_meta(ctx.profile_meta_key) or {}).get("n", 0)
        if not model or not profile_n:
            return None
        profile_ids = [f"{ctx.vector_prefix}{n}" for n in range(profile_n)]
        vecs = ctx.store.get_vectors([i.id for i in pool] + profile_ids + fb.liked_ids + fb.disliked_ids, model)
        profile = np.array([vecs[p] for p in profile_ids if p in vecs])
        if not len(profile):
            return None
        liked = np.array([vecs[i] for i in fb.liked_ids if i in vecs])
        disliked = np.array([vecs[i] for i in fb.disliked_ids if i in vecs])

        def scale(cos: float) -> float:   # MiniLM cosines for related text sit around 0.2-0.7
            return _clip((cos - 0.1) / 0.6, 0.0, 1.0)

        out: list[tuple[float | None, float, float]] = []
        for item in pool:
            v = vecs.get(item.id)
            if v is None:
                out.append((None, 0.0, 0.0))
                continue
            out.append((scale(float(np.max(profile @ v))),
                        scale(float(np.max(liked @ v))) if len(liked) else 0.0,
                        scale(float(np.mean(disliked @ v))) if len(disliked) else 0.0))
        return out

    def _trust(self, sources: set[str]) -> float:
        plugins = {s.split(":", 1)[0] for s in sources}
        base = max(self.params.trust.get(p, self.params.aggregator_trust) for p in plugins)
        return _clip(base + 0.1 * (len(sources) - 1), 0.0, 1.0)

    # -- the learned heads ------------------------------------------------

    @staticmethod
    def _matrix(features: list[dict[str, Any]]) -> np.ndarray:
        return np.array([[float(f.get(name, 0.0)) for name in FEATURES] for f in features])

    def _predict(self, model: dict, features: list[dict[str, Any]]) -> dict[str, np.ndarray]:
        X = self._matrix(features)
        return {h: m.predict(X) for h, m in model["heads"].items()}

    def _load_model(self, ctx: Context) -> dict | None:
        if self.params.model == "rules":
            return None
        path = ctx.scoped_models_dir / MODEL_FILE
        if not path.exists():
            return None
        try:
            with path.open("rb") as fh:
                model = pickle.load(fh)
        except Exception:
            ctx.log.exception("could not load %s; using rules", path)
            return None
        return model if model.get("features") == FEATURES else None

    def training_rows(self, ctx: Context) -> list[tuple[Item, dict[str, bool], float, datetime]]:
        """(item, targets, weight, when) for every labelled item, plus digest items passed over without a label."""
        history: dict[str, list] = {}
        for lab in ctx.labels():
            history.setdefault(lab.item_id, []).append(lab)
        cutoff = datetime.combine(type(self).today(), time(), tzinfo=timezone.utc) - PASSED_OVER_AFTER
        passed = [i for i in ctx.shown_unlabelled(cutoff) if i not in history]
        items = {i.id: i for i in ctx.known_items(list(history) + passed)}
        rows = []
        for item_id, labs in history.items():
            item = items.get(item_id)
            if item is None or not item.why.get("features") or labs[-1].label == "new":
                continue
            seq = [lab.label for lab in labs]
            rows.append((item, targets(seq), max(LABEL_WEIGHT.get(x, 1.0) for x in seq), labs[-1].at))
        for item_id in passed:
            item = items.get(item_id)
            if item is not None and item.why.get("features"):
                rows.append((item, {"apply": False, "save": False, "dismiss": False}, PASSED_OVER_WEIGHT, cutoff))
        return sorted(rows, key=lambda r: r[3])

    def fit(self, ctx: Context) -> dict:
        """Train one head per action, compare the learned value with the rules on the most recent weeks (a time
        split, never random), and promote only on a clear top-K win for items you saved or applied to."""
        rows = self.training_rows(ctx)
        X = self._matrix([item.why["features"] for item, *_ in rows]) if rows else np.zeros((0, len(FEATURES)))
        y = {h: np.array([t[h] for _, t, *_ in rows], dtype=bool) for h in HEADS}
        w = np.array([weight for _, _, weight, _ in rows])
        report: dict[str, Any] = {"live": "rules", "labels": len(rows),
                                  "counts": {h: int(y[h].sum()) for h in HEADS}, "trained_at": to_iso(utcnow())}
        trainable = [h for h in HEADS if min(y[h].sum(), len(rows) - y[h].sum()) >= self.params.min_per_class]
        if len(rows) < self.params.min_labels or "save" not in trainable:
            report["decision"] = (f"waiting for labels: need {self.params.min_labels} labelled items with "
                                  f"{self.params.min_per_class} saved and {self.params.min_per_class} not")
            return self._save_report(ctx, report)

        cutoff = rows[-1][3] - timedelta(weeks=self.params.test_weeks)
        test = np.array([when >= cutoff for *_, when in rows])
        promoted = False
        if test.sum() >= self.params.top_k and all(len(set(y[h][~test])) == 2 for h in trainable):
            shadow = {h: Logit.fit(X[~test], y[h][~test], w[~test]) for h in trainable}
            learned = self._learned_value(shadow, X[test], [rows[i] for i in np.flatnonzero(test)])
            rules = [item.why.get("rules", {}).get("fit", 0.0) for (item, *_), t in zip(rows, test) if t]
            positive = y["save"][test].tolist()
            p_rules = precision_at(self.params.top_k, rules, positive)
            p_learned = precision_at(self.params.top_k, learned, positive)
            promoted = p_learned >= p_rules + self.params.promote_margin
            report.update(test_size=int(test.sum()), test_from=to_iso(cutoff),
                          precision_rules=round(p_rules, 4), precision_learned=round(p_learned, 4),
                          decision=("promoted" if promoted else "rules stay") +
                          f": top-{self.params.top_k} precision {p_learned:.2f} learned vs {p_rules:.2f} rules"
                          f" (needs +{self.params.promote_margin})")
        else:
            report["decision"] = (f"rules stay: need {self.params.top_k}+ labels in the last "
                                  f"{self.params.test_weeks} weeks and both outcomes before them")
        heads = {h: Logit.fit(X, y[h], w) for h in trainable}
        report["heads"] = {h: dict(sorted(((n, round(float(c), 3)) for n, c in zip(FEATURES, m.coef)),
                                          key=lambda kv: -abs(kv[1]))[:8]) for h, m in heads.items()}
        report["live"] = "learned" if promoted else "rules"
        with (ctx.scoped_models_dir / MODEL_FILE).open("wb") as fh:
            pickle.dump({"heads": heads, "features": FEATURES, "promoted": promoted}, fh)
        return self._save_report(ctx, report)

    def _learned_value(self, heads: dict[str, Logit], X: np.ndarray, rows: list) -> list[float]:
        p = {h: m.predict(X) for h, m in heads.items()}
        out = []
        for n, (item, *_) in enumerate(rows):
            fit = item.why.get("rules", {}).get("fit", 0.0)
            probs = {h: float(p[h][n]) if h in p else (1.0 - fit if h == "dismiss" else fit) for h in HEADS}
            out.append(self.value(probs, item.why["features"], item)[0])
        return out

    @staticmethod
    def _save_report(ctx: Context, report: dict) -> dict:
        ctx.store.set_meta(ctx.meta_key("rank.report"), report)
        return report
