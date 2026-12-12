"""Reference and prior-art contract, resolved against a supplied offline corpus.

No network is used. A reference is checked three ways:

* syntactically (DOI and arXiv identifier grammar, impossible arXiv months, dates after the reference date);
* against the corpus (title, first author, year, quotations), which can prove a mismatch;
* for existence, which a closed corpus can only confirm. A well-formed identifier that is absent from the
  corpus is reported as `ref.unresolved` (needs external evidence), never as verified and never as proven
  fabricated.

Novelty is asymmetric by design: a corpus can prove prior art (reject) but can never prove priority, so a
"first" or "novel" claim is at best inconclusive and a human is told why.
"""

from __future__ import annotations

import re

from .contracts import ASSURANCE_RECOMPUTED, ResultBuilder

DOI = re.compile(r"^10\.\d{4,9}/[^\s]+$")
ARXIV_NEW = re.compile(r"^(\d{2})(\d{2})\.(\d{4,5})(v\d+)?$")
ARXIV_OLD = re.compile(r"^[a-z\-]+(\.[A-Z]{2})?/(\d{2})(\d{2})\d{3}(v\d+)?$")
WORD = re.compile(r"[a-z0-9]+")
STOP = {"a", "an", "the", "of", "for", "and", "in", "on", "to", "with", "by", "via", "is", "are", "using", "from"}


def _tokens(text: str) -> set[str]:
    return {w for w in WORD.findall((text or "").lower()) if w not in STOP}


def _similar(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def _surname(name: str) -> str:
    name = name.strip()
    if "," in name:
        return name.split(",")[0].strip().lower()
    return name.split()[-1].lower() if name.split() else ""


def _arxiv_month(identifier: str):
    new, old = ARXIV_NEW.match(identifier), ARXIV_OLD.match(identifier)
    if new:
        year, month = int(new.group(1)), int(new.group(2))
        digits = len(new.group(3))
        # The 4-digit sequence format applies to 0704-1412, the 5-digit format from 1501.
        valid = 1 <= month <= 12 and ((year, month) >= (7, 4)) and (digits == 4 if (year, month) <= (14, 12) else digits == 5)
        return (2000 + year, month) if valid else None
    if old:
        year, month = int(old.group(2)), int(old.group(3))
        year += 1900 if year >= 91 else 2000
        return (year, month) if 1 <= month <= 12 and year <= 2007 else None
    return None


def _norm(identifier: str) -> str:
    return re.sub(r"^(doi:|https?://(dx\.)?doi\.org/|arxiv:)", "", identifier.strip(), flags=re.I).lower()


def verify_references(bundle: dict) -> dict:
    builder = ResultBuilder("reference_integrity", bundle.get("id", "references"))
    builder.quality = {"deterministic_validators": True, "hash_pinned_inputs": bool(bundle.get("corpus")), "raw_data_available": True}
    builder.reproducibility = {"status": "deterministic", "runs": 1, "note": "Offline corpus lookup; no network."}
    ref_date = bundle.get("reference_date", "2026-12-12")
    ref_year, ref_month = int(ref_date[:4]), int(ref_date[5:7])
    corpus = bundle.get("corpus", [])
    by_id: dict[str, dict] = {}
    for record in corpus:
        for key in ("doi", "arxiv"):
            if record.get(key):
                by_id[_norm(record[key])] = record
    references = bundle.get("references", [])
    builder.metrics = {"references": len(references), "corpus_records": len(corpus)}
    resolved = 0
    seen: dict[str, dict] = {}

    for ref in references:
        key = ref.get("key", ref.get("title", "?")[:30])
        identifiers = [(kind, ref[kind]) for kind in ("doi", "arxiv") if ref.get(kind)]
        ok_syntax = True
        for kind, value in identifiers:
            norm = _norm(value)
            valid = bool(DOI.match(norm)) if kind == "doi" else _arxiv_month(norm) is not None
            builder.test(f"{key}:{kind}-syntax", "reference", valid, observed=value)
            if not valid:
                ok_syntax = False
                builder.add("ref.invalid_identifier", f"Reference {key}: {kind} {value!r} is not a valid identifier", subject=key)
                builder.counterexample("ref.invalid_identifier", {"reference": key, kind: value}, f"a valid {kind}", value,
                                       "Malformed or impossible identifier", "grammar_check")
            elif kind == "arxiv":
                year, month = _arxiv_month(norm)
                if (year, month) > (ref_year, ref_month):
                    builder.add("ref.future_date", f"Reference {key}: arXiv {value} is dated {year}-{month:02d}, after {ref_date}", subject=key)
                    builder.test(f"{key}:arxiv-date", "reference", False, observed=[year, month])
                    ok_syntax = False
            prior = seen.get(norm)
            if prior and _similar(prior.get("title", ""), ref.get("title", "")) < 0.5:
                builder.add("ref.duplicate_identifier", f"{value} is attached to two different titles: {prior.get('title')!r} and "
                            f"{ref.get('title')!r}", subject=key)
                builder.test(f"{key}:duplicate", "reference", False)
            seen.setdefault(norm, ref)
        if ref.get("year") and int(ref["year"]) > ref_year:
            builder.add("ref.future_date", f"Reference {key} is dated {ref['year']}, after {ref_date}", subject=key)
            builder.test(f"{key}:year", "reference", False)
            continue
        if not ok_syntax:
            continue
        record = next((by_id[_norm(v)] for _, v in identifiers if _norm(v) in by_id), None)
        if record is None and not identifiers:
            record = next((r for r in corpus if _similar(r.get("title", ""), ref.get("title", "")) >= 0.9), None)
        if record is None:
            builder.add("ref.unresolved", f"Reference {key} is not in the supplied corpus; its existence is unverified", subject=key,
                        title=ref.get("title"))
            continue
        resolved += 1
        mismatches = []
        if _similar(record.get("title", ""), ref.get("title", "")) < 0.6:
            mismatches.append(("title", record.get("title"), ref.get("title")))
        if ref.get("year") and record.get("year") and int(ref["year"]) != int(record["year"]):
            mismatches.append(("year", record["year"], ref["year"]))
        if ref.get("authors") and record.get("authors") and _surname(ref["authors"][0]) != _surname(record["authors"][0]):
            mismatches.append(("first_author", record["authors"][0], ref["authors"][0]))
        builder.test(f"{key}:metadata", "reference", not mismatches, observed=mismatches)
        if mismatches:
            builder.add("ref.metadata_mismatch", f"Reference {key} contradicts the corpus record on: " + ", ".join(m[0] for m in mismatches),
                        subject=key, mismatches=[{"field": f, "corpus": c, "cited": r} for f, c, r in mismatches])
            builder.counterexample("ref.metadata_mismatch", {"reference": key, "field": mismatches[0][0]}, mismatches[0][1],
                                   mismatches[0][2], "Cited metadata differs from the corpus record", "corpus_lookup")
        quote = ref.get("quote")
        if quote:
            source = " ".join(WORD.findall(((record.get("text") or "") + " " + (record.get("abstract") or "")).lower()))
            wanted = " ".join(WORD.findall(quote.lower()))
            if not source.strip():
                builder.add("ref.unresolved", f"Reference {key}: the corpus has no text to check the quotation against", subject=key)
            else:
                found = wanted in source
                builder.test(f"{key}:quote", "reference", found, observed=quote[:80])
                if not found:
                    builder.add("ref.quote_not_found", f"The quotation attributed to {key} does not appear in the source", subject=key,
                                quote=quote[:120])
                    builder.counterexample("ref.quote_not_found", {"reference": key}, "quotation present in source", quote[:120],
                                           "Quotation absent from the cited text", "corpus_lookup")
    builder.metrics["resolved"] = resolved
    builder.assurance = ASSURANCE_RECOMPUTED
    return builder.build()


def verify_novelty(bundle: dict) -> dict:
    """Prior-art overlap against the corpus. Priority claims can be rejected but never verified."""
    builder = ResultBuilder("novelty_prior_art", bundle.get("id", "novelty"))
    builder.quality = {"deterministic_validators": True, "hash_pinned_inputs": bool(bundle.get("corpus")), "raw_data_available": True}
    builder.reproducibility = {"status": "deterministic", "runs": 1, "note": "Keyword coverage against the supplied corpus."}
    contribution = bundle["contribution"]
    year = int(contribution.get("year", 9999))
    keywords = {k.lower() for k in contribution.get("keywords", [])}
    threshold = float(bundle.get("overlap_threshold", 0.75))
    statement = _tokens(contribution.get("statement", "")) | _tokens(" ".join(keywords))
    overlaps = []
    for record in bundle.get("corpus", []):
        if int(record.get("year", 0)) > year:
            continue
        text_tokens = _tokens(" ".join([record.get("title", ""), record.get("abstract", "")]))
        if not keywords:
            coverage = len(statement & text_tokens) / len(statement) if statement else 0.0
        else:
            coverage = sum(1 for k in keywords if _tokens(k) <= text_tokens) / len(keywords)
        if coverage >= threshold:
            overlaps.append((coverage, record))
    overlaps.sort(key=lambda x: -x[0])
    builder.metrics = {"corpus_records": len(bundle.get("corpus", [])), "overlapping_records": len(overlaps), "threshold": threshold}
    builder.test("prior_art", "novelty", not overlaps, observed=[r.get("title") for _, r in overlaps[:5]])
    if overlaps:
        coverage, record = overlaps[0]
        builder.add("novelty.prior_art_overlap", f"{len(overlaps)} earlier work(s) cover the claimed contribution, e.g. "
                    f"{record.get('title')!r} ({record.get('year')}, keyword coverage {coverage:.0%})",
                    works=[{"title": r.get("title"), "year": r.get("year"), "coverage": round(c, 2)} for c, r in overlaps[:5]])
        builder.counterexample("novelty.prior_art_overlap", {"contribution": contribution.get("statement", "")[:120]},
                               "no earlier work with the same contribution", record.get("title"),
                               "Earlier work in the corpus covers the contribution", "corpus_overlap")
    claims_priority = bool(contribution.get("claims_priority", True))
    search = bundle.get("search") or {}
    if claims_priority:
        if not (search.get("databases") and search.get("queries") and search.get("date")):
            builder.add("novelty.search_incomplete", "The prior-art search is not documented (databases, queries and date)")
        builder.add("novelty.priority_unverifiable", "A closed corpus cannot establish that nothing earlier exists; a priority claim "
                    "needs a documented exhaustive search and expert judgment")
    builder.notes.append("Novelty is never verified: a corpus can reject a claim by showing prior art but cannot establish priority.")
    return builder.build()
