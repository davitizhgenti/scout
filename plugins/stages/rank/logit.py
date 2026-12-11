"""Weighted, L2-regularised logistic regression in numpy: all the learning the ranker needs.

Features are standardised with the training set's mean and spread, then fitted by Newton's method (IRLS). A few
hundred labelled rows and a few dozen features fit in milliseconds."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class Logit:
    mean: np.ndarray
    scale: np.ndarray
    coef: np.ndarray        # one weight per feature, on standardised features
    bias: float

    @classmethod
    def fit(cls, X: np.ndarray, y: np.ndarray, weight: np.ndarray | None = None, l2: float = 1.0,
            iterations: int = 25) -> Logit:
        X, y = np.asarray(X, dtype=float), np.asarray(y, dtype=float)
        w = np.ones(len(y)) if weight is None else np.asarray(weight, dtype=float)
        mean, scale = X.mean(axis=0), X.std(axis=0)
        scale[scale == 0] = 1.0
        Z = np.hstack([(X - mean) / scale, np.ones((len(X), 1))])
        beta = np.zeros(Z.shape[1])
        penalty = np.full(Z.shape[1], l2)
        penalty[-1] = 0.0                                    # the bias is not shrunk
        for _ in range(iterations):
            p = _sigmoid(Z @ beta)
            gradient = Z.T @ (w * (p - y)) + penalty * beta
            hessian = (Z * (w * p * (1 - p))[:, None]).T @ Z + np.diag(penalty) + 1e-9 * np.eye(len(beta))
            step = np.linalg.solve(hessian, gradient)
            beta -= step
            if np.max(np.abs(step)) < 1e-6:
                break
        return cls(mean, scale, beta[:-1], float(beta[-1]))

    def predict(self, X: np.ndarray) -> np.ndarray:
        """P(y = 1) for each row."""
        return _sigmoid(((np.asarray(X, dtype=float) - self.mean) / self.scale) @ self.coef + self.bias)


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(z, -30, 30)))
