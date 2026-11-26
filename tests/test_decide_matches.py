import pandas as pd

from wdi.identity_resolution import decide_matches as dm


def test_select_one_to_one():
    pairs = pd.DataFrame({"s": [0, 0, 1], "t": [0, 1, 0], "score": [0.9, 0.8, 0.7]})
    assert len(dm.select(pairs, "all_above")) == 3
    for how in ("greedy", "stable"):
        assert list(dm.select(pairs, how).index) == [0]
    assert sorted(zip(*(dm.select(pairs, "bipartite")[c] for c in "st"))) == [(0, 1), (1, 0)]  # sum 1.5 beats 0.9


def test_select_is_the_same_in_every_process():
    """PyDI's bipartite matching walks a set of the record ids; with string ids its order, and so the pairs kept among
    ties, changed with Python's hash seed."""
    import os
    import subprocess
    import sys

    script = ("import pandas as pd; from wdi.identity_resolution import decide_matches as dm; "
              "p = pd.DataFrame([(s, t, 1.0) for s in range(12) for t in range(12) if (s + t) % 3], "
              "columns=['s', 't', 'score']); "
              "print(sorted(map(tuple, dm.select(p, 'bipartite')[['s', 't']].values.tolist())))")
    runs = {subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True,
                           env={**os.environ, "PYTHONHASHSEED": seed}).stdout for seed in ("1", "2", "3")}
    assert len(runs) == 1
