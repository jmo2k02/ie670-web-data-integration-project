# Name metrics compare main names; name variants get their own metric

OpenAlex lists other people's names among an author's name variants, often co-authors: Zhenbing Liu has the
variants Cheng Lu and Weixing Li, and Karl Tuyls has Ann Nowe. 1,764 of the 32,649 seed authors (5.4 %) have a
variant that shares no word with their main name. The name metrics took the best score over all variants, so
OpenAlex "Zhenbing Liu" against DBLP "Cheng Lu" scored a Jaro-Winkler of 1.0. Because co-authors also share
titles, such a pair looks like a sure match, both to the matchers and to the probes that look for corner cases.

We decided that the name metrics (Jaro-Winkler, Levenshtein, token Jaccard) compare the two records' main names
only, and that the best score over all name variants becomes a metric of its own. A learned matcher can then
learn how far to trust the variants, and probes see the main names.

## Considered options

- **Keep only the variants that share a word with the main name.** Rejected: it also drops real spellings, such
  as "T Stuetzle" for Thomas Stützle, "J.M. Clellan" for James H. McClellan and "D. DeRoure" for David De Roure.
- **Keep the best score over all variants (as before).** Rejected: co-authors get a name similarity of 1.0.
