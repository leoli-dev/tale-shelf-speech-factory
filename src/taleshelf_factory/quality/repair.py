"""本机有限次数的重新规划，已经通过的片段保持不变。"""

from pathlib import Path
from taleshelf_factory.processing.section import canonical, plan, sha, Section
from taleshelf_factory.speedlab.common import digest, han, speech_chars
from taleshelf_factory.speedlab.checks import targets
from taleshelf_factory.processing.book import END, SOFT, CLOSE
from taleshelf_factory.audio.assembly import durable
from taleshelf_factory.storage.reuse import link


def divide(work, span):
    a, b = span["start_char"], span["end_char"]
    text = work["text"][a:b]
    readings = [
        dict(r, start_char=r["start_char"] - a, end_char=r["end_char"] - a)
        for r in work["readings"]
        if a <= r["start_char"] and r["end_char"] <= b
    ]
    cuts = []
    left = 0
    for i, c in enumerate(text):
        if c not in END | SOFT or i < left:
            continue
        k = i + 1
        while k < len(text) and text[k] in CLOSE | END:
            k += 1
        if any(r["start_char"] < k < r["end_char"] for r in readings):
            continue
        minimum = 3 if readings else 4
        if speech_chars(text[left:k]) < minimum or speech_chars(text[k:]) < minimum:
            continue
        # Keep breathing room at existing punctuation. Never insert a word-level cut.
        cuts.append(dict(end_char=k, pause_ms=165 if c in END else 100))
        left = k
        if len(cuts) == 6:
            break
    if not cuts:
        return [span]
    # Isolate a difficult pronunciation with the nearest punctuation on either
    # side. Preserve the surrounding clauses instead of fragmenting them, too.
    marked = [r for r in readings if r.get("phonetic")]
    if marked:
        endpoints = set()
        for r in marked:
            before = [c["end_char"] for c in cuts if c["end_char"] <= r["start_char"]]
            after = [c["end_char"] for c in cuts if c["end_char"] >= r["end_char"]]
            if before:
                endpoints.add(max(before))
            if after:
                endpoints.add(min(after))
        cuts = [c for c in cuts if c["end_char"] in endpoints]
    else:
        sentences = [c for c in cuts if c["pause_ms"] == 165]
        if sentences:
            cuts = sentences
    if not cuts:
        return [span]
    cuts.append(dict(end_char=len(text), pause_ms=span["row"]["pause_ms"]))
    try:
        spec = Section(
            text=text,
            revision_id=work["revision_id"],
            model=work["model"],
            speed=work["speed"],
            reference_text=work["reference_text"],
            readings=readings,
            breaks=cuts,
        )
        pieces = plan(spec)
    except ValueError:
        return [span]
    if len(pieces) < 2 or any(not z["row"] for z in pieces):
        return [span]
    joined = "".join(p["row"]["spoken"] for p in pieces)
    key = lambda text: "".join(c for c in text if c.isalnum())
    if key(joined) != key(span["row"]["spoken"]):
        return [span]
    cursor = 0
    marks = []
    for p in pieces:
        marks.extend((cursor + i, sound) for i, sound in targets(p["row"]))
        cursor += len(han(p["row"]["spoken"]))
        p["start_char"] += a
        p["end_char"] += a
    if marks != targets(span["row"]):
        return [span]
    return pieces


def stage(source: Path, target: Path, work, result, number):
    prior = result["picks"]
    spans = []
    carried = {}
    links = []
    j = i = 0
    for span in work["spans"]:
        if not span["row"]:
            spans.append(span)
            continue
        pick = prior[i]
        if not pick["reasons"]:
            old = source / "parts" / f"{i}-{pick['attempt']}.wav"
            if digest(old) != pick["wav_sha256"]:
                raise ValueError("carry-over file changed")
            carried[str(j)] = {
                k: pick[k]
                for k in ("samples", "wav_sha256", "marks", "aligned", "homophones", "alternate")
            }
            carried[str(j)]["particles"] = pick.get("particles", 0)
            links.append((old, j))
            pieces = [span]
        else:
            pieces = divide(work, span)
        for part in pieces:
            spans.append(dict(part, row=dict(part["row"], id=str(len(spans)))))
            j += 1
        i += 1
    if i != len(prior) or len(carried) != result["approved"] or len(spans) > 6000:
        return None
    new = dict(work, spans=spans, reuse=carried, reuse_engine=result["engine"], repair_round=number)
    body = canonical(new).encode()
    target.mkdir(exist_ok=True)
    path = target / "work.json"
    if path.exists() and path.read_bytes() != body:
        raise ValueError("repair plan changed")
    (target / "parts").mkdir(exist_ok=True)
    link(source / "reference.wav", target / "reference.wav")
    for src, idx in links:
        link(src, target / "parts" / f"{idx}-1.wav")
    durable(path, body)
    durable(target / "work.sha256", sha(body).encode("ascii"))
    return new
