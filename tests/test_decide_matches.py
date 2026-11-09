import pandas as pd

from wdi.identity_resolution import decide_matches as dm


def test_select_one_to_one():
    pairs = pd.DataFrame({"s": [0, 0, 1], "t": [0, 1, 0], "score": [0.9, 0.8, 0.7]})
    assert len(dm.select(pairs, "all_above")) == 3
    for how in ("greedy", "stable"):
        assert list(dm.select(pairs, how).index) == [0]
    assert sorted(zip(*(dm.select(pairs, "bipartite")[c] for c in "st"))) == [(0, 1), (1, 0)]  # sum 1.5 beats 0.9
