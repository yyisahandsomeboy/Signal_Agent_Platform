"""Protocol-agnostic knowledge and source-symbol search engine with pre-recall blind-mode filtering.

Discovers per-protocol `protocols/<id>/knowledge_manifest.json` manifests, indexes
documentation headings and code symbols (`.py`, `.m`, `.cpp`/`.h`), and serves fast
structured snippet retrieval with exact file paths and line ranges.

Contains ZERO protocol-specific identifiers.
"""

import hashlib
import json
import math
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .paths import PLATFORM_ROOT, PROTOCOLS_DIR


TOKEN_RE = re.compile(r"0x[0-9a-fA-F]+|[A-Za-z_][A-Za-z0-9_.-]{1,48}|[0-9]+(?:\.[0-9]+)?|[\u4e00-\u9fff]{2,8}")
HEX_RE = re.compile(r"0x[0-9a-fA-F]{2,16}")
PY_DEF_RE = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)\s*(\([^)]*\))?")
M_FUNC_RE = re.compile(r"^\s*function\s+(?:[^=]+=\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*(\([^)]*\))?")
CPP_FUNC_RE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_:<>*&\s]+)\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^;]*\)\s*(?:const\s*)?\{")
MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")

MAX_FILE_BYTES = 256 * 1024
CODE_KINDS = frozenset(("symbol_py", "symbol_matlab", "symbol_cpp"))
DOC_KINDS = frozenset(("doc", "formula"))


def _tokenize(text: str) -> List[str]:
    raw = TOKEN_RE.findall(text.lower())
    out: List[str] = []
    for tok in raw:
        out.append(tok)
        # Also split hyphenated or dotted tokens for flexible recall (e.g. crc-24 -> crc, 24)
        if "-" in tok or "." in tok or "_" in tok:
            for part in re.split(r"[-._]+", tok):
                if len(part) >= 2 and part != tok:
                    out.append(part)
    return out


def _extract_tags(text: str, symbol: str, rel_path: str) -> List[str]:
    tags: List[str] = []
    seen: Set[str] = set()
    for h in HEX_RE.findall(text):
        hl = h.upper()
        if hl not in seen:
            seen.add(hl)
            tags.append(hl)
    stem = Path(rel_path).stem
    for item in (stem, symbol):
        s = item.strip()
        if s and s.lower() not in seen and len(s) <= 48:
            seen.add(s.lower())
            tags.append(s)
    return tags[:16]


def _chunk_markdown(protocol: str, rel_path: str, lines: List[str]) -> List[Dict[str, Any]]:
    chunks: List[Dict[str, Any]] = []
    stem = Path(rel_path).stem
    sections: List[Tuple[str, int, int]] = []
    cur_title = stem
    cur_start = 1

    for idx, line in enumerate(lines, 1):
        m = MD_HEADING_RE.match(line)
        if m:
            if idx > cur_start:
                sections.append((cur_title, cur_start, idx - 1))
            cur_title = m.group(2).strip()
            cur_start = idx
    if cur_start <= len(lines):
        sections.append((cur_title, cur_start, len(lines)))

    for title, s_line, e_line in sections:
        # Split overly long sections into <= 45-line overlapping windows
        step = 36
        win = 45
        pos = s_line
        while pos <= e_line:
            end = min(e_line, pos + win - 1)
            body = "\n".join(lines[pos - 1 : end]).strip()
            if body:
                kind = "formula" if ("$$" in body or "0x" in body and "CRC" in body.upper()) else "doc"
                chunks.append({
                    "chunk_id": f"{protocol}:{kind}:{stem}#L{pos}-L{end}",
                    "protocol": protocol,
                    "kind": kind,
                    "path": rel_path,
                    "symbol": title[:120],
                    "line_start": pos,
                    "line_end": end,
                    "tags": _extract_tags(body, title, rel_path),
                    "content_hash": hashlib.sha256(body.encode("utf-8")).hexdigest()[:16],
                    "snippet": body[:1400],
                })
            if end >= e_line:
                break
            pos += step
    return chunks


def _chunk_code_file(protocol: str, rel_path: str, lines: List[str], kind: str) -> List[Dict[str, Any]]:
    chunks: List[Dict[str, Any]] = []
    stem = Path(rel_path).stem
    if kind == "symbol_py":
        pat = PY_DEF_RE
    elif kind == "symbol_matlab":
        pat = M_FUNC_RE
    else:
        pat = CPP_FUNC_RE

    anchors: List[Tuple[str, int]] = []
    for idx, line in enumerate(lines, 1):
        m = pat.match(line)
        if m:
            sig = line.strip()[:120]
            anchors.append((sig, idx))

    if not anchors:
        # Fallback: file header chunk
        end = min(len(lines), 60)
        body = "\n".join(lines[:end]).strip()
        if body:
            chunks.append({
                "chunk_id": f"{protocol}:{kind}:{stem}#L1-L{end}",
                "protocol": protocol,
                "kind": kind,
                "path": rel_path,
                "symbol": stem,
                "line_start": 1,
                "line_end": end,
                "tags": _extract_tags(body, stem, rel_path),
                "content_hash": hashlib.sha256(body.encode("utf-8")).hexdigest()[:16],
                "snippet": body[:1400],
            })
        return chunks

    for i, (sig, start) in enumerate(anchors):
        nxt = anchors[i + 1][1] - 1 if i + 1 < len(anchors) else len(lines)
        end = min(nxt, start + 55)
        body = "\n".join(lines[start - 1 : end]).strip()
        if not body:
            continue
        chunks.append({
            "chunk_id": f"{protocol}:{kind}:{stem}#L{start}-L{end}",
            "protocol": protocol,
            "kind": kind,
            "path": rel_path,
            "symbol": sig,
            "line_start": start,
            "line_end": end,
            "tags": _extract_tags(body, sig, rel_path),
            "content_hash": hashlib.sha256(body.encode("utf-8")).hexdigest()[:16],
            "snippet": body[:1400],
        })
    return chunks


def _generic_term_variants(term: str) -> Set[str]:
    """Generate simple separator-agnostic variants of a blocked term (purely generic)."""
    t = term.strip().lower()
    if not t:
        return set()
    out = {t}
    if re.search(r"[\s_-]", t):
        for sep in ("", " ", "_", "-"):
            out.add(re.sub(r"[\s_-]+", sep, t))
    else:
        # Insert optional space/underscore between alpha prefix and trailing digits (e.g. code5 -> code 5, code_5)
        m = re.fullmatch(r"([a-z]{2,16})([0-9]{1,4})", t)
        if m:
            a, b = m.group(1), m.group(2)
            out.update({f"{a} {b}", f"{a}_{b}", f"{a}-{b}"})
    return {x for x in out if len(x) >= 2}


class KnowledgeIndex:
    """In-memory BM25-style index over protocol knowledge manifests with strict pre-recall filtering."""

    def __init__(self, platform_root: Path = PLATFORM_ROOT, protocols_dir: Path = PROTOCOLS_DIR):
        self.platform_root = Path(platform_root).resolve()
        self.protocols_dir = Path(protocols_dir).resolve()
        self._chunks: List[Dict[str, Any]] = []
        self._searchable_lower: List[str] = []
        self._doc_tf: List[Dict[str, int]] = []
        self._doc_len: List[int] = []
        self._df: Dict[str, int] = {}
        self._avg_dl: float = 1.0
        self._alias_groups: Dict[str, List[List[str]]] = {}
        self._built = False

    def rebuild(self) -> None:
        self._chunks.clear()
        self._searchable_lower.clear()
        self._doc_tf.clear()
        self._doc_len.clear()
        self._df.clear()
        self._alias_groups.clear()

        if self.protocols_dir.is_dir():
            for child in sorted(self.protocols_dir.iterdir()):
                if not child.is_dir() or child.name.startswith(("_", ".")):
                    continue
                mpath = child / "knowledge_manifest.json"
                if not mpath.is_file():
                    continue
                self._load_manifest(child.name, mpath)

        # Build TF/DF statistics
        total_len = 0
        for chunk in self._chunks:
            haystack = "\n".join([
                chunk["path"],
                chunk["symbol"],
                " ".join(chunk.get("tags") or []),
                chunk["snippet"],
            ])
            self._searchable_lower.append(haystack.lower())
            toks = _tokenize(haystack)
            # Boost filename & symbol tokens
            sym_toks = _tokenize(chunk["path"] + " " + chunk["symbol"])
            tf: Dict[str, int] = {}
            for t in toks:
                tf[t] = tf.get(t, 0) + 1
            for t in sym_toks:
                tf[t] = tf.get(t, 0) + 3
            self._doc_tf.append(tf)
            dlen = sum(tf.values())
            self._doc_len.append(dlen)
            total_len += dlen
            for t in tf:
                self._df[t] = self._df.get(t, 0) + 1

        self._avg_dl = (total_len / len(self._chunks)) if self._chunks else 1.0
        self._built = True

    def _load_manifest(self, protocol: str, manifest_path: Path) -> None:
        doc = json.loads(manifest_path.read_text(encoding="utf-8"))
        pid = str(doc.get("protocol") or protocol)
        exclude_parts = set(str(x).lower() for x in (doc.get("exclude_path_parts") or []))
        # Always exclude private judge & runtime answer directories
        exclude_parts.update({"judge_v1", "private-policy.json", "__pycache__", ".git"})

        # Load alias groups for blind-mode equivalence family expansion
        groups: List[List[str]] = []
        raw_groups = doc.get("blind_alias_groups") or []
        if isinstance(raw_groups, dict):
            for vals in raw_groups.values():
                if isinstance(vals, list):
                    groups.append([str(v).strip().lower() for v in vals if str(v).strip()])
        elif isinstance(raw_groups, list):
            for vals in raw_groups:
                if isinstance(vals, list):
                    groups.append([str(v).strip().lower() for v in vals if str(v).strip()])
        self._alias_groups[pid] = groups

        seen_files: Set[Path] = set()
        for src in doc.get("sources") or []:
            if not isinstance(src, dict):
                continue
            rel_base = str(src.get("path") or "").strip()
            if not rel_base:
                continue
            base_dir = self.platform_root / rel_base
            if not base_dir.exists():
                continue
            globs = src.get("globs") or ["*.md", "*.py", "*.m", "*.cpp"]
            files: List[Path] = []
            if base_dir.is_file():
                files = [base_dir]
            else:
                for pattern in globs:
                    files.extend(sorted(base_dir.rglob(pattern)))

            for fpath in files:
                if not fpath.is_file():
                    continue
                resolved = fpath.resolve()
                if resolved in seen_files:
                    continue
                try:
                    size = fpath.stat().st_size
                except OSError:
                    continue
                if size == 0 or size > MAX_FILE_BYTES:
                    continue
                try:
                    rel_str = str(fpath.relative_to(self.platform_root))
                except ValueError:
                    rel_str = str(fpath)
                low_rel = rel_str.lower()
                if any(part in low_rel for part in exclude_parts):
                    continue
                seen_files.add(resolved)

                try:
                    text = fpath.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                lines = text.splitlines()
                ext = fpath.suffix.lower()
                if ext in (".md", ".txt"):
                    self._chunks.extend(_chunk_markdown(pid, rel_str, lines))
                elif ext == ".py":
                    self._chunks.extend(_chunk_code_file(pid, rel_str, lines, "symbol_py"))
                elif ext == ".m":
                    self._chunks.extend(_chunk_code_file(pid, rel_str, lines, "symbol_matlab"))
                elif ext in (".cpp", ".cc", ".c", ".h", ".hpp"):
                    self._chunks.extend(_chunk_code_file(pid, rel_str, lines, "symbol_cpp"))

    def ensure_built(self) -> None:
        if not self._built:
            self.rebuild()

    def expand_blocked_terms(
        self,
        blocked_terms: Optional[Sequence[str]],
        protocol: Optional[str] = None,
    ) -> Set[str]:
        """Expand blocked terms across declared equivalence alias families and generic variants."""
        self.ensure_built()
        expanded: Set[str] = set()
        for raw in blocked_terms or []:
            expanded.update(_generic_term_variants(str(raw)))
        if not expanded:
            return expanded

        # Match against protocol manifest alias groups
        target_protocols = [protocol] if protocol and protocol in self._alias_groups else list(self._alias_groups.keys())
        changed = True
        while changed:
            changed = False
            for pid in target_protocols:
                for grp in self._alias_groups.get(pid, []):
                    grp_variants: Set[str] = set()
                    for alias in grp:
                        grp_variants.update(_generic_term_variants(alias))
                    if expanded & grp_variants:
                        before = len(expanded)
                        expanded.update(grp_variants)
                        if len(expanded) > before:
                            changed = True
        return expanded

    def search(
        self,
        query: str,
        *,
        protocol: Optional[str] = None,
        kind: str = "all",
        limit: int = 5,
        blocked_terms: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Search indexed chunks with mandatory pre-recall blocked-term exclusion."""
        t0 = time.perf_counter()
        self.ensure_built()
        limit = max(1, min(20, int(limit)))
        kind_l = (kind or "all").strip().lower()
        q_tokens = _tokenize(query or "")
        q_lower = (query or "").strip().lower()

        expanded_blocked = self.expand_blocked_terms(blocked_terms, protocol=protocol)
        n_docs = max(1, len(self._chunks))

        # Step 1: Pre-recall filtering (strictly remove blocked chunks before any scoring!)
        candidate_indices: List[int] = []
        filtered_out = 0
        for idx, chunk in enumerate(self._chunks):
            if protocol and chunk["protocol"] != protocol:
                continue
            ckind = chunk["kind"]
            if kind_l == "code" and ckind not in CODE_KINDS:
                continue
            if kind_l == "doc" and ckind not in DOC_KINDS:
                continue
            hay = self._searchable_lower[idx]
            if expanded_blocked and any(term in hay for term in expanded_blocked):
                filtered_out += 1
                continue
            candidate_indices.append(idx)

        # Step 2: BM25 + exact phrase bonus on surviving candidate pool only
        k1 = 1.5
        b = 0.75
        scored: List[Tuple[float, int]] = []
        for idx in candidate_indices:
            tf = self._doc_tf[idx]
            dlen = self._doc_len[idx]
            score = 0.0
            matched_tokens = 0
            for qt in q_tokens:
                freq = tf.get(qt, 0)
                if freq <= 0:
                    continue
                matched_tokens += 1
                df = self._df.get(qt, 1)
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                score += idf * (freq * (k1 + 1.0)) / (freq + k1 * (1.0 - b + b * dlen / self._avg_dl))
            if score <= 0.0:
                continue
            # Coverage bonus when multiple distinct query tokens appear in the same chunk
            if len(q_tokens) > 1:
                score *= 1.0 + 0.5 * (matched_tokens / len(set(q_tokens)))
            # Exact phrase / filename stem / hex constant boost
            chunk = self._chunks[idx]
            hay_l = self._searchable_lower[idx]
            if q_lower and q_lower in hay_l:
                score *= 1.6
            if any(qt in Path(chunk["path"]).stem.lower() for qt in q_tokens if len(qt) >= 4):
                score *= 1.35
            for qt in q_tokens:
                if qt.startswith("0x") and qt in hay_l:
                    score *= 1.5
            scored.append((score, idx))

        scored.sort(key=lambda pair: (-pair[0], self._chunks[pair[1]]["chunk_id"]))
        results: List[Dict[str, Any]] = []
        for sc, idx in scored[:limit]:
            c = dict(self._chunks[idx])
            c["score"] = round(float(sc), 4)
            results.append(c)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "query": query,
            "protocol": protocol,
            "kind": kind_l,
            "total_indexed": len(self._chunks),
            "filtered_by_blind_policy": filtered_out,
            "blocked_term_count": len(expanded_blocked),
            "elapsed_ms": elapsed_ms,
            "results": results,
        }


_DEFAULT_INDEX: Optional[KnowledgeIndex] = None


def get_knowledge_index() -> KnowledgeIndex:
    global _DEFAULT_INDEX
    if _DEFAULT_INDEX is None:
        _DEFAULT_INDEX = KnowledgeIndex()
    return _DEFAULT_INDEX


def search_knowledge(
    query: str,
    *,
    protocol: Optional[str] = None,
    kind: str = "all",
    limit: int = 5,
    blocked_terms: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    return get_knowledge_index().search(
        query,
        protocol=protocol,
        kind=kind,
        limit=limit,
        blocked_terms=blocked_terms,
    )
