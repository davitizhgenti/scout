"""Set `kind`.

1. A source hint when the source is unambiguous (Codeforces -> competition).
2. Optional (ML extra): SetFit, a few-shot fine-tune on kind_examples.yaml.
3. Fallback: keyword rules on the title, then the description.
"""

from __future__ import annotations

import re
from typing import Any

import yaml
from pydantic import BaseModel, Field

from scout.core.sdk import Context, Item, KINDS, Stage, stage

MODEL_DIR = "classify-setfit"     # under the data volume's models/ directory
TRUSTED_SOURCES = ["codeforces", "clist", "recurring"]

# Checked in order: the first kind with a matching rule wins.
RULES: list[tuple[str, re.Pattern]] = [(kind, re.compile(pattern, re.I)) for kind, pattern in [
    ("summer_school", r"\b(?:summer|winter|spring)\s+school\b"),
    ("internship", r"\bintern(?:ship)?s?\b|\bspring\s+week\b|\binsight\s+(?:day|week|program\w*)\b|"
                   r"\bsummer\s+analyst\b|\boff[-\s]cycle\b|\bplacement\b|\bwerkstudent\b|\bpraktikum\b|"
                   r"\btrading\s+academy\b|\bkickstarter\b|\btrainee(?:ship)?s?\b|\bstage\b(?=.*\b(?:trading|quant))"),
    ("competition", r"\b(?:competition|contest|olympiad|hackathon|datathon|challenge|estimathon|"
                    r"prosperity|codeforces|round\s*#?\d+|cup|tournament)\b"),
    ("scholarship", r"\b(?:scholarships?|bursary|bursaries|stipend|grant|tuition\s+waiver|excellence\s+award)\b"),
    ("exchange", r"\b(?:exchange\s+(?:program\w*|semester|student)|erasmus|ISEP|study\s+abroad|visiting\s+student|"
                 r"(?:individual|bilateral)\s+exchange)\b"),
    ("research", r"\b(?:research\s+(?:fellowship|internship|program\w*|assistant)|summer\s+research|"
                 r"\bREU\b|undergraduate\s+research|research\s+student)\b"),
    ("event", r"\b(?:webinar|workshop|conference|(?:open|trading|discovery|career)\s+days?|info(?:rmation)?\s+session|meetup|career\s+fair|"
              r"networking\s+event|masterclass)\b"),
    ("job", r"\b(?:engineer|developer|analyst|trader|researcher|scientist|associate|graduate\s+program\w*|"
            r"full[-\s]time|new\s+grad)\b"),
]]


def keyword_kind(text: str) -> str | None:
    for kind, pattern in RULES:
        if pattern.search(text):
            return kind
    return None


def load_examples(path) -> tuple[list[str], list[str]]:
    data = yaml.safe_load(path.read_text()) or {}
    texts, labels = [], []
    for kind, titles in data.items():
        if kind not in KINDS:
            raise ValueError(f"{path}: unknown kind {kind!r}")
        for title in titles or []:
            texts.append(str(title))
            labels.append(kind)
    return texts, labels


@stage("classify")
class Classify(Stage):
    dry_run = True
    class Params(BaseModel):
        examples: str = Field("config/kind_examples.yaml", description="YAML of example titles per kind; trains the few-shot classifier")
        model: str | None = Field("sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", description="Embedding model SetFit fine-tunes (ml extra); null uses keyword rules only")
        trusted_sources: list[str] = Field(TRUSTED_SOURCES, description="Sources whose own kind is kept as is (a Codeforces round is always a competition)")
        min_confidence: float = Field(0.5, description="Below this SetFit probability the keyword rules decide instead")
        epochs: int = Field(1, description="SetFit training epochs when the model is (re)trained")

    def __init__(self, params: Params):
        super().__init__(params)
        self._setfit: Any = None
        self._setfit_unavailable = params.model is None

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        undecided = []
        for item in items:
            if item.kind and item.source.split(":", 1)[0] in self.params.trusted_sources:
                continue
            undecided.append(item)
        predictions = self._predict([i.title for i in undecided], ctx)
        for item, predicted in zip(undecided, predictions):
            item.kind = (predicted or keyword_kind(item.title)
                         or item.kind or keyword_kind(item.description[:500]))
        return items

    # -- SetFit -----------------------------------------------------------

    def _predict(self, titles: list[str], ctx: Context) -> list[str | None]:
        model = self._load(ctx) if titles else None
        if model is None:
            return [None] * len(titles)
        probs = model.predict_proba(titles)
        labels = model.labels
        out: list[str | None] = []
        for row in probs:
            row = [float(p) for p in row]
            best = max(range(len(row)), key=row.__getitem__)
            out.append(labels[best] if row[best] >= self.params.min_confidence else None)
        return out

    def _load(self, ctx: Context) -> Any:
        if self._setfit is not None or self._setfit_unavailable:
            return self._setfit
        try:
            from setfit import SetFitModel
        except ImportError:
            ctx.log.warning("setfit is not installed; classify uses keyword rules")
            self._setfit_unavailable = True
            return None
        path = ctx.models_dir / MODEL_DIR
        if not path.exists():
            self.fit(ctx)   # first run with the ML extra: train once (seconds on ~150 titles)
        if path.exists():
            self._setfit = SetFitModel.from_pretrained(str(path)).to(ctx.device)
        return self._setfit

    def fit(self, ctx: Context) -> dict | None:
        try:
            from datasets import Dataset
            from setfit import SetFitModel, Trainer, TrainingArguments
        except ImportError:
            return {"skipped": "setfit is not installed"}
        if self.params.model is None:
            return {"skipped": "no base model configured"}
        texts, labels = load_examples(ctx.path(self.params.examples))
        kinds = sorted(set(labels))
        model = SetFitModel.from_pretrained(self.params.model, labels=kinds).to(ctx.device)
        ctx.log.info("training the kind classifier on %d examples (once; saved for next time)", len(texts))
        args = TrainingArguments(num_epochs=self.params.epochs, batch_size=16, show_progress_bar=False,
                                 logging_strategy="no", report_to="none",
                                 output_dir=str(ctx.models_dir / f"{MODEL_DIR}-checkpoints"))
        trainer = Trainer(model=model, args=args,
                          train_dataset=Dataset.from_dict({"text": texts, "label": labels}))
        trainer.train()
        model.save_pretrained(str(ctx.models_dir / MODEL_DIR))
        self._setfit = model
        return {"examples": len(texts), "kinds": kinds}
