# Researcher Integration

Integrates AI researchers from DBLP and OpenAlex into one schema and measures how far the two sources overlap.

## Language

### Overlap

**Confirmed by ORCID**:
A researcher whose ORCID iD occurs in both data sets.
_Avoid_: ORCID match, true overlap

**Shared DOIs**:
The DOIs that occur in the works of both records of a pair.
_Avoid_: common works, DOI matches

**DOI partner**:
The one record of the other data set that has the most shared DOIs with a record, with no tie, and that has the most shared DOIs with this record in turn (mutual).
_Avoid_: best match, DOI candidate

**Confirmed by DOI**:
A record whose DOI partner has at least the configured minimum of shared DOIs.
_Avoid_: DOI overlap, DOI match
