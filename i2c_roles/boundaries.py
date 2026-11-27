"""Recognize completely framed I2C traces even when sampled data and clock edges coincide."""

from identify import evaluate,identify


def identify_with_boundaries(trace):
    first=identify(trace)
    counts=first["physical_edge_counts"]
    candidates=[]
    for c,nc in counts.items():
        if nc<35:
            continue
        for d,nd in counts.items():
            if c==d or nd<2:
                continue
            row=evaluate(trace,c,d)
            complete=row["complete_bytes"]
            closed=row["closed_segments"]
            exact=(closed>=1 and complete>=2 and row["acknowledged_bytes"]>=1 and
                   row["start_edges"]==row["stop_edges"]==closed and row["invalid_segments"]==0
                   and 0<=row["rising_edges"]-9*complete<=closed)
            if row["passes"] or exact:
                candidates.append({"scl":c,"sda":d,"complete_framing":exact,"original_gates":row["passes"]})
    pair=[candidates[0]["scl"],candidates[0]["sda"]] if len(candidates)==1 else None
    decision="identified" if pair else "ambiguous" if candidates else "no qualifying I2C pair"
    return {**first,"original_pair":first["pair"],"pair":pair,"decision":decision,
            "qualified_pairs":[[c["scl"],c["sda"]] for c in candidates],"witnesses":candidates}
