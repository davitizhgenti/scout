"""Score every active item and explain the score in `why`.

Rules score (always computed, from day one):

    0.35 relevance   BM25 against profile.md and liked items; cosine with vectors
    0.25 taxonomy    weighted keyword hits from taxonomy.yaml (+ feedback nudges), capped
    0.20 urgency     by days to deadline
    0.10 kind        prior per kind
    0.10 trust       official source 1.0, aggregator 0.4, +0.1 per extra sighting

A learned logistic regression runs in shadow once trained, and replaces the rules
only after `fit` promotes it on top-k precision over the most recent labels.
Items the scorer is least sure about are flagged `explore`.
"""

from __future__ import annotations

import math
import pickle
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable, ClassVar, Literal

import numpy as np
import yaml
from pydantic import BaseModel, Field
from rank_bm25 import BM25Okapi

from opp.core.domains import covers
from opp.core.item import KINDS, Item, to_iso, utcnow
from opp.core.plugin import Context, Stage
from opp.core.registry import stage
from opp.core.text import tokenize

WEIGHTS = {"relevance": 0.35, "taxonomy": 0.25, "urgency": 0.20, "kind": 0.10, "trust": 0.10}
TOPIC_WEIGHT = 0.10   # added on top, only for a feed that chose topics and whose weights do not say otherwise
KIND_PRIOR = {"scholarship": 1.0, "research": 0.9, "competition": 0.8, "internship": 0.8,
              "summer_school": 0.8, "exchange": 0.7, "job": 0.6, "event": 0.5}
UNKNOWN_KIND_PRIOR = 0.5
TRUST = {"greenhouse": 1.0, "lever": 1.0, "ashby": 1.0, "recurring": 1.0, "codeforces": 1.0,
         "clist": 1.0, "ingest": 1.0, "mailbox": 0.7, "imap": 0.7}
AGGREGATOR_TRUST = 0.4
TIER_WEIGHTS = {"A": 3.0, "B": 2.0, "C": 1.0, "negative": -3.0}
ORG_PRIOR = 2.0
TAXONOMY_CAP = 6.0
NUDGE_STEP, NUDGE_LIMIT = 0.1, 1.0
POSITIVE = {"applied": 3.0, "saved": 2.0, "up": 1.0}
NEGATIVE = {"down": 1.0, "dismissed": 0.5}
MODEL_FILE = "rank-lr.pkl"
NO_DEADLINE_DAYS = 365

FEATURES = ["relevance", "relevance_bm25", "sim_liked_max", "sim_disliked_mean",
            "tier_A", "tier_B", "tier_C", "tier_negative", "org_prior", "trust", "sightings",
            "days_to_deadline", "deadline_known", "remote", "country_known",
            "eligible", "needs_visa", "check_eligibility", "for_you"] + [f"kind_{k}" for k in KINDS]


class _BM25(BM25Okapi):
    """BM25 with Lucene's IDF, which stays positive: Okapi's IDF is zero or negative
    for terms in half the corpus or more, which wrecks small pools."""

    def _calc_idf(self, nd: dict[str, int]) -> None:
        self.idf = {word: math.log(1 + (self.corpus_size - freq + 0.5) / (freq + 0.5))
                    for word, freq in nd.items()}


def urgency(days: int | None) -> float:
    if days is None:
        return 0.1
    for limit, value in ((7, 1.0), (14, 0.7), (30, 0.4), (90, 0.2)):
        if days <= limit:
            return value
    return 0.1


def _norm_org(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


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

    @classmethod
    def load(cls, path) -> Taxonomy:
        data = yaml.safe_load(path.read_text()) or {}
        tiers = data.get("tiers") or {}
        unknown = set(tiers) - set(TIER_WEIGHTS)
        if unknown:
            raise ValueError(f"{path}: unknown tiers {', '.join(sorted(unknown))}")
        return cls(tiers={t: [str(x) for x in terms or []] for t, terms in tiers.items()},
                   orgs=[str(o) for o in data.get("orgs") or []])

    def hits(self, text: str) -> dict[str, list[str]]:
        lowered = text.lower()
        return {tier: [term for term, p in patterns if p.search(lowered)]
                for tier, patterns in self._patterns.items()}

    def org(self, name: str | None) -> str | None:
        """The prior org this item belongs to ('drweng' matches 'DRW')."""
        if not name:
            return None
        n = _norm_org(name)
        for org, key in self._orgs:
            if key and n and (n.startswith(key) or key.startswith(n)):
                return org
        return None


@dataclass
class Feedback:
    """Labels turned into what the rules scorer needs."""
    term_nudge: dict[str, float] = field(default_factory=dict)
    org_nudge: dict[str, float] = field(default_factory=dict)
    liked_ids: list[str] = field(default_factory=list)
    disliked_ids: list[str] = field(default_factory=list)
    liked_text: list[str] = field(default_factory=list)


def _match_text(item: Item) -> str:
    """The text taxonomy terms are matched against, for scoring and feedback alike."""
    return f"{item.title}\n{item.org or ''}\n{item.description}"


def _clip(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def precision_at(k: int, scores: list[float], positive: list[bool]) -> float:
    order = sorted(range(len(scores)), key=lambda i: -scores[i])[:k]
    return sum(positive[i] for i in order) / len(order) if order else 0.0


@stage("rank")
class Rank(Stage):
    today: ClassVar[Callable[[], date]] = date.today

    class Params(BaseModel):
        taxonomy: str = Field("config/taxonomy.yaml", description="Weighted keywords and favoured organisations")
        model: Literal["auto", "rules", "learned"] = Field("auto", description="auto: the learned model once it is promoted, else rules; rules: never use it; learned: always")
        explore: int = Field(3, description="Feed places reserved for items the scorer is least sure about (flagged explore)")
        protect_top: int = Field(15, description="Exploration never picks items already in the top N")
        weights: dict[str, float] = Field(WEIGHTS, description="Weight of each rules-score component: relevance, taxonomy, urgency, kind, trust")
        trust: dict[str, float] = Field(TRUST, description="Trust of each source plugin, 0-1; unlisted sources get aggregator_trust")
        aggregator_trust: float = Field(AGGREGATOR_TRUST, description="Trust of sources not listed in trust; each extra sighting adds 0.1")
        min_labels: int = Field(100, description="Labels needed before the learned model is trained")
        min_per_class: int = Field(20, description="Positive and negative labels each needed before training")
        test_weeks: int = Field(4, description="Most recent weeks of labels used as the time-split test set")
        top_k: int = Field(15, description="Precision is measured over the top K items of the test set")
        promote_margin: float = Field(0.05, description="How much better than the rules the learned model's top-K precision must be to be promoted")

    def __init__(self, params: Params):
        super().__init__(params)
        self._taxonomy: Taxonomy | None = None

    def taxonomy(self, ctx: Context) -> Taxonomy:
        """The feed's own keywords and organisations when it has any, else the shared taxonomy file."""
        if self._taxonomy is None:
            feed = ctx.feed
            if feed is not None and (feed.keywords or feed.orgs):
                self._taxonomy = Taxonomy(tiers={t: list(w) for t, w in feed.keywords.items()}, orgs=list(feed.orgs))
            else:
                path = ctx.path(self.params.taxonomy)
                self._taxonomy = Taxonomy.load(path) if path.exists() else Taxonomy()
        return self._taxonomy

    # -- run --------------------------------------------------------------

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        today = type(self).today()
        batch = {i.id for i in items}
        # Re-score the whole active set so feedback and urgency reach older items too.
        pool = items + [i for i in ctx.pool(today) if i.id not in batch]
        if not pool:
            return items
        taxonomy = self.taxonomy(ctx)
        feedback = self._feedback(ctx, taxonomy, {i.id: i for i in pool})
        features = self._features(pool, ctx, taxonomy, feedback, today)

        model = self._load_model(ctx)
        learned = self._predict(model, features) if model else None
        live = learned is not None and (self.params.model == "learned"
                                        or (self.params.model == "auto" and model["promoted"]))
        for n, item in enumerate(pool):
            weights = self.params.weights
            f = features[n]
            components = {
                "relevance": f["relevance"],
                "taxonomy": _clip(f["_taxonomy_raw"] / TAXONOMY_CAP, 0.0, 1.0),
                "urgency": urgency(None if not f["deadline_known"] else int(f["days_to_deadline"])),
                "kind": KIND_PRIOR.get(item.kind or "", UNKNOWN_KIND_PRIOR),
                "trust": f["trust"],
            }
            if ctx.feed and ctx.feed.topics:
                components["topic"] = 1.0 if any(covers(c, t) for c in ctx.feed.topics for t in item.topics) else 0.0
                weights = {"topic": TOPIC_WEIGHT, **self.params.weights}
            matched = ctx.notes.get(item.id, {}).get("match") or item.why.get("match")
            rules = sum(weights.get(c, 0.0) * v for c, v in components.items())
            item.why = {c: round(weights.get(c, 0.0) * v, 4) for c, v in components.items()}
            item.why.update(
                rules_score=round(rules, 4), scorer="learned" if live else "rules",
                terms=f["_terms"], org_prior=f["_org"],
                features={k: round(v, 4) for k, v in f.items() if not k.startswith("_")},
            )
            if matched:
                item.why["match"] = matched
            if learned is not None:
                item.why["learned"] = round(float(learned[n]), 4)
            item.score = round(float(learned[n]) if live else rules, 4)
        self._mark_explore(pool, learned if live else None)
        return pool

    def _feedback(self, ctx: Context, taxonomy: Taxonomy, pool: dict[str, Item]) -> Feedback:
        labels = ctx.labels()
        if not labels:
            return Feedback()
        ids = {lab.item_id for lab in labels}
        known = {i.id: i for i in ctx.known_items(ids - set(pool))}
        known.update({k: v for k, v in pool.items() if k in ids})
        fb = Feedback()
        for lab in labels:          # every up/down nudges, in order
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
        latest = {lab.item_id: lab for lab in labels}   # labels come oldest first
        for item_id, lab in latest.items():
            if item_id not in known:
                continue
            if lab.label in POSITIVE:   # liked items join the relevance profile
                fb.liked_ids.append(item_id)
                fb.liked_text.append(f"{known[item_id].title} {known[item_id].description[:1000]}")
            elif lab.label in NEGATIVE:
                fb.disliked_ids.append(item_id)
        return fb

    def _features(self, pool: list[Item], ctx: Context, taxonomy: Taxonomy,
                  fb: Feedback, today: date) -> list[dict[str, Any]]:
        bm25 = self._bm25(pool, ctx.profile, fb)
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
            f: dict[str, Any] = {
                "relevance": relevance, "relevance_bm25": bm25[n],
                "sim_liked_max": liked_max, "sim_disliked_mean": disliked_mean,
                **{f"tier_{t}": float(len(hits.get(t, []))) for t in TIER_WEIGHTS},
                "org_prior": 1.0 if org else 0.0,
                "trust": self._trust(seen),
                "sightings": float(len(seen)),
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
            }
            out.append(f)
        return out

    @staticmethod
    def _bm25(pool: list[Item], profile: str, fb: Feedback) -> list[float]:
        query = list(dict.fromkeys(tokenize(profile + " " + " ".join(fb.liked_text))))
        corpus = [tokenize(f"{i.title} {i.title} {i.org or ''} {i.description[:3000]}") for i in pool]
        if not query or not any(corpus):
            return [0.0] * len(pool)
        scores = _BM25([doc or ["_"] for doc in corpus]).get_scores(query)
        top = float(np.max(scores))
        return [float(s) / top if top > 0 else 0.0 for s in scores]

    @staticmethod
    def _similarities(pool: list[Item], ctx: Context, fb: Feedback) -> list[tuple[float, float, float]] | None:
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

        out = []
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

    def _mark_explore(self, pool: list[Item], probabilities: np.ndarray | None) -> None:
        for item in pool:
            item.explore = False
        candidates = [i for i in pool if i.status == "new"]
        if not self.params.explore or len(candidates) <= self.params.protect_top:
            return
        ranked = sorted(candidates, key=lambda i: -(i.score or 0.0))
        rest = ranked[self.params.protect_top:]
        if probabilities is not None:
            uncertainty = {i.id: 1 - 2 * abs(i.score - 0.5) for i in rest}
        else:   # before a model: mid-range rule scores, by percentile within the pool
            order = sorted(candidates, key=lambda i: i.score or 0.0)
            pct = {i.id: n / max(len(order) - 1, 1) for n, i in enumerate(order)}
            uncertainty = {i.id: 1 - 2 * abs(pct[i.id] - 0.5) for i in rest}
        for item in sorted(rest, key=lambda i: -uncertainty[i.id])[: self.params.explore]:
            item.explore = True
            item.why["uncertainty"] = round(uncertainty[item.id], 4)

    # -- learned model ----------------------------------------------------

    @staticmethod
    def _vector(features: dict[str, Any]) -> list[float]:
        return [float(features.get(name, 0.0)) for name in FEATURES]

    def _predict(self, model: dict, features: list[dict[str, Any]]) -> np.ndarray | None:
        try:
            return model["pipeline"].predict_proba(np.array([self._vector(f) for f in features]))[:, 1]
        except Exception:   # a stale or incompatible model must not break ranking
            return None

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

    def fit(self, ctx: Context) -> dict:
        """Train on labelled items, compare with the rules on the most recent weeks
        (time split, never random), and promote only on a clear top-k win."""
        latest = ctx.latest_labels()
        items = {i.id: i for i in ctx.known_items(latest)}
        rows = [(items[k], lab) for k, lab in latest.items()
                if k in items and items[k].why.get("features") and lab.label in POSITIVE | NEGATIVE]
        pos = sum(lab.label in POSITIVE for _, lab in rows)
        report: dict[str, Any] = {"live": "rules", "labels": len(rows), "positives": pos,
                                  "negatives": len(rows) - pos, "trained_at": to_iso(utcnow())}
        if len(rows) < self.params.min_labels or min(pos, len(rows) - pos) < self.params.min_per_class:
            report["decision"] = (f"waiting for labels: need {self.params.min_labels} with "
                                  f"{self.params.min_per_class} of each class")
            return self._save_report(ctx, report)
        try:
            from sklearn.linear_model import LogisticRegression
            from sklearn.pipeline import make_pipeline
            from sklearn.preprocessing import StandardScaler
        except ImportError:
            report["decision"] = "scikit-learn is not installed"
            return self._save_report(ctx, report)

        rows.sort(key=lambda r: r[1].at)
        X = np.array([self._vector(item.why["features"]) for item, _ in rows])
        y = np.array([lab.label in POSITIVE for _, lab in rows], dtype=int)
        w = np.array([POSITIVE.get(lab.label) or NEGATIVE[lab.label] for _, lab in rows])
        rules = [item.why.get("rules_score", item.score or 0.0) for item, _ in rows]
        cutoff = rows[-1][1].at - timedelta(weeks=self.params.test_weeks)
        test = np.array([lab.at >= cutoff for _, lab in rows])

        def new_model():
            return make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000))

        promoted = False
        if test.sum() >= self.params.top_k and len(set(y[~test])) == 2:
            shadow = new_model().fit(X[~test], y[~test], logisticregression__sample_weight=w[~test])
            learned = shadow.predict_proba(X[test])[:, 1].tolist()
            positive = y[test].astype(bool).tolist()
            p_rules = precision_at(self.params.top_k, [r for r, t in zip(rules, test) if t], positive)
            p_learned = precision_at(self.params.top_k, learned, positive)
            promoted = p_learned >= p_rules + self.params.promote_margin
            report.update(test_size=int(test.sum()), test_from=to_iso(cutoff),
                          precision_rules=round(p_rules, 4), precision_learned=round(p_learned, 4),
                          decision=("promoted" if promoted else "rules stay") +
                          f": top-{self.params.top_k} precision {p_learned:.2f} learned vs {p_rules:.2f} rules"
                          f" (needs +{self.params.promote_margin})")
        else:
            report["decision"] = (f"rules stay: need {self.params.top_k}+ labels in the last "
                                  f"{self.params.test_weeks} weeks and both classes before them")

        final = new_model().fit(X, y, logisticregression__sample_weight=w)
        coefficients = final.named_steps["logisticregression"].coef_[0]
        report["coefficients"] = dict(sorted(((n, round(float(c), 3)) for n, c in zip(FEATURES, coefficients)),
                                             key=lambda kv: -abs(kv[1]))[:10])
        report["live"] = "learned" if promoted else "rules"
        with (ctx.scoped_models_dir / MODEL_FILE).open("wb") as fh:
            pickle.dump({"pipeline": final, "features": FEATURES, "promoted": promoted}, fh)
        return self._save_report(ctx, report)

    @staticmethod
    def _save_report(ctx: Context, report: dict) -> dict:
        ctx.store.set_meta(ctx.meta_key("rank.report"), report)
        return report
