"""Combined score (WDI05, slide 21: combine similarity scores): one score per candidate pair from its similarity
metrics, by a weighted rule (slide 11) or a learned model (slides 72 to 75).

Every feature set of similarity_metrics.FEATURE_SETS is tried with every matcher (compare_models()). Models are
trained on the train pairs of the gold standard (of the strategy of gold_standard), with their hyperparameters chosen by cross-validation that keeps a
seed author in one fold; their thresholds are tuned on the validation pairs. The winner has the best F1 on the
validation pairs, then on all pairs of the validation people. Only train and validation are read here, never
the test set.

Outputs: <target>_scores.parquet (openalex_id, source_id, the record positions s and t, and the score of the winner,
in the order of the similarity table: all that decide_matches needs of a pair) and models.json (per target every
combination as the evaluation shows it, and the winner).

Adding a matcher (WEB-29): give learner() a branch with the unfitted model and its hyperparameter grid (or
fit_matcher() one for a matcher that learns nothing, like rule), then name it in matchers in config.yaml.
"""

import itertools
import json
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

from wdi.identity_resolution import gold_standard as gs
from wdi.identity_resolution import similarity_metrics as sm
from wdi.identity_resolution.records import TARGETS


def rule_score(frame: pd.DataFrame, columns: list[str], weights: dict) -> np.ndarray:
    """Linearly weighted rule of slide 11; the weights of the features of this feature set, scaled to sum 1."""
    used = {c: w for c, w in weights.items() if c in columns}
    return sum(frame[c].astype(float).fillna(0).to_numpy() * w for c, w in used.items()) / sum(used.values())


def learner(name: str, seed: int):
    """(unfitted model, hyperparameters to try) of slides 73 and 75."""
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from xgboost import XGBClassifier

    if name == "logreg":
        model = make_pipeline(SimpleImputer(add_indicator=True), StandardScaler(),
                              LogisticRegression(max_iter=2000, random_state=seed))
        return model, {"logisticregression__C": [0.1, 1, 10]}
    if name == "random_forest":
        return (RandomForestClassifier(n_estimators=300, class_weight="balanced", n_jobs=-1, random_state=seed),
                {"max_depth": [6, None], "min_samples_leaf": [1, 3]})
    if name == "xgboost":
        return (XGBClassifier(n_estimators=300, learning_rate=0.05, n_jobs=-1, random_state=seed, verbosity=0),
                {"max_depth": [3, 5], "min_child_weight": [1, 3]})
    raise ValueError(f"Unknown matcher {name}")


def fit_matcher(name: str, columns: list[str], train: pd.DataFrame, weights: dict, seed: int):
    """A function from a frame of pairs to scores, the chosen hyperparameters and what the model found important."""
    if name == "rule":
        return (lambda frame: rule_score(frame, columns, weights)), {}, {c: w for c, w in weights.items() if c in columns}
    from sklearn.model_selection import GridSearchCV, GroupKFold

    x = train[columns].astype(float)
    groups = train.s  # a seed author stays in one fold
    folds = min(3, groups.nunique(), int(train.label.sum()), int((1 - train.label).sum()))
    model, grid = learner(name, seed)
    if folds > 1:
        search = GridSearchCV(model, grid, cv=GroupKFold(folds), scoring="f1", n_jobs=1)
        search.fit(x, train.label, groups=groups)
        model, params = search.best_estimator_, dict(search.best_params_)
    else:
        model.fit(x, train.label)
        params = {}
    return ((lambda frame: model.predict_proba(frame[columns].astype(float))[:, 1]), params,
            importances(model, columns))


def fit_fixed_matcher(winner: dict, train: pd.DataFrame, weights: dict, seed: int):
    """Fit a selected winner (matcher, feature set, hyperparameters) on train and return its score function."""
    columns = sm.FEATURE_SETS[winner["features"]]
    if winner["matcher"] == "rule":
        return lambda frame: rule_score(frame, columns, weights)
    model, _ = learner(winner["matcher"], seed)
    model.set_params(**winner["params"])
    model.fit(train[columns].astype(float), train.label)
    return lambda frame: model.predict_proba(frame[columns].astype(float))[:, 1]


def importances(model, columns: list[str]) -> dict:
    final = model[-1] if hasattr(model, "steps") else model
    values = final.coef_[0][:len(columns)] if hasattr(final, "coef_") else final.feature_importances_
    return dict(sorted(((c, round(float(v), 4)) for c, v in zip(columns, values)), key=lambda kv: -abs(kv[1])))


def best_threshold(y: np.ndarray, scores: np.ndarray) -> float:
    if len(set(y)) < 2:
        return 0.5
    from sklearn.metrics import precision_recall_curve

    precision, recall, thresholds = precision_recall_curve(y, scores)
    f1 = 2 * precision * recall / np.maximum(precision + recall, 1e-12)
    return float(thresholds[int(np.argmax(f1[:-1]))])


def compare_models(table: pd.DataFrame, pairs: pd.DataFrame, world: gs.AllPairs, c: dict, say) -> tuple[list, dict]:
    """Every feature set with every matcher; the winner by gold validation F1, then F1 on all pairs of the
    validation people."""
    train, valid = pairs[pairs.split == "train"], pairs[pairs.split == "validation"]
    grid, winner = [], None
    for columns_name, name in itertools.product(c["feature_sets"], c["matchers"]):
        columns = sm.FEATURE_SETS[columns_name]
        score, params, important = fit_matcher(name, columns, train, c["rule_weights"], c["seed"])
        threshold = best_threshold(valid.label.to_numpy(), score(valid))
        kept = table[score(table) >= threshold]
        row = {"features": columns_name, "matcher": name, "threshold": round(threshold, 4), "params": params,
               "validation": gs.on_gold(valid.label.to_numpy(), score(valid) >= threshold),
               "validation_all_pairs": world.score(kept, "validation"), "importance": important}
        grid.append(row)
        say(f"{columns_name} / {name}: gold validation F1 {row['validation']['f1']}, "
            f"all pairs F1 {row['validation_all_pairs']['f1']}")
        # few validation pairs often tie; the same scores on all pairs of the validation people then decide
        rank = (row["validation"]["f1"], row["validation_all_pairs"]["f1"])
        if winner is None or rank > winner["rank"]:
            winner = {"row": row, "score": score, "rank": rank}
    return grid, winner


WINNER = ("features", "matcher", "params", "threshold", "importance")
PAIR = ["openalex_id", "source_id", "s", "t"]  # the columns of the similarity table in the scores


def file(target: str) -> str:
    return f"{target}_scores.parquet"


OUTPUTS = (*(file(t) for t in TARGETS), "models.json")


def run(similarities: dict[str, Path], gold: dict[str, Path], out_dir: Path, c: dict, say=lambda m: None) -> dict:
    """The models of every target that the gold standard did not skip, from the files of similarity_metrics and
    gold_standard. Writes OUTPUTS into out_dir (an empty table for a skipped target); models.json is the result."""
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    before = json.loads(gold["gold_standard.json"].read_text(encoding="utf-8"))
    models = {}
    for source in TARGETS:
        done = before[source]
        scores = pd.DataFrame(columns=[*PAIR, "score"])
        if "skipped" in done:
            models[source] = done
        else:
            table = pd.read_parquet(similarities[sm.file(source)])
            pairs = gs.labelled(source, table, gs.read_gold(gold[gs.GOLD], source, ("train", "validation")))
            world = gs.AllPairs.read(*(gold[f] for f in gs.files(source).values()))
            grid, winner = compare_models(table, pairs, world, c, lambda m: say(f"{source}: {m}"))
            row = winner["row"]
            say(f"{source}: winner on validation: {row['features']} / {row['matcher']}")
            scores = table[PAIR].assign(score=winner["score"](table))
            models[source] = {"models": grid, "winner": {k: row[k] for k in WINNER}}
        scores.to_parquet(out_dir / file(source), index=False)
    (out_dir / "models.json").write_text(json.dumps(models, indent=2, ensure_ascii=False, default=str) + "\n",
                                         encoding="utf-8")
    return models
