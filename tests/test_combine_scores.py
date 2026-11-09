import numpy as np
import pandas as pd

from researchers import config
from wdi.identity_resolution import combine_scores as cs
from wdi.identity_resolution import similarity_metrics as sm


def test_rule_scales_the_weights_of_the_feature_set():
    frame = pd.DataFrame({"name_jaro_winkler": [1.0, 0.5], "title_overlap": [1.0, np.nan], "mutual_best": [True, False]})
    weights = config()["combine_scores"]["rule_weights"]
    assert np.allclose(cs.rule_score(frame, sm.NAME, weights), [1.0, 0.5])  # only name_jaro_winkler: weight 1
    columns = ["name_jaro_winkler", "title_overlap", "mutual_best"]
    used = sum(weights[c] for c in columns)
    assert np.allclose(cs.rule_score(frame, columns, weights), [1.0, 0.5 * weights["name_jaro_winkler"] / used])


def test_matchers_learn_from_train_pairs():
    rng = np.random.default_rng(0)
    train = pd.DataFrame({c: rng.random(60) for c in sm.NAME}).assign(s=np.arange(60) // 2)
    train["label"] = (train.name_jaro_winkler > 0.5).astype(float)
    score, params, important = cs.fit_matcher("logreg", sm.NAME, train, {}, 42)  # xgboost: test_matching_evaluation
    assert params and next(iter(important)) == "name_jaro_winkler"
    assert ((score(train) >= 0.5) == (train.label == 1)).mean() > 0.9
    assert cs.best_threshold(np.array([0, 0, 1, 1]), np.array([0.1, 0.4, 0.35, 0.8])) == 0.35
