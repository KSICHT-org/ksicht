from collections import defaultdict
from difflib import SequenceMatcher
import hashlib
import json
import re

from .models.accounts import Participant
from .models.schools import IgnoredSchoolDuplicate, School, infer_school_category, normalize_search_text

_NOISE_WORDS = re.compile(
    r"\b(gymnazium|gymnasium|stredni|stredna|skola|prumyslova|priemyselna|odborna|"
    r"zakladni|zakladna|prispevkova|organizace|s\.?\s*r\.?\s*o\.?|o\.?\s*p\.?\s*s\.?|"
    r"a\.?\s*s\.?|z\.?\s*s\.?|z\.?\s*u\.?|p\.?\s*o\.?|mesto|praha)\b"
)


def _norm_key(city: str, name: str) -> tuple[str, str]:
    return (normalize_search_text(city), normalize_search_text(name))


def encode_variant_item(norm_city: str, norm_name: str) -> str:
    return json.dumps([norm_city, norm_name], ensure_ascii=False, separators=(",", ":"))


def decode_variant_item(raw: str) -> tuple[str, str] | None:
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(parsed, list) and len(parsed) == 2 and all(isinstance(v, str) for v in parsed):
        return (parsed[0], parsed[1]) if parsed[1].strip() else None
    return None


def _core_name(name: str) -> str:
    norm = normalize_search_text(name)
    cleaned = _NOISE_WORDS.sub(" ", norm)
    cleaned = re.sub(r"[^a-z0-9 ]+", " ", cleaned)
    return " ".join(cleaned.split()) or norm


def _city_base(city: str) -> str:
    """Group 'Praha 6' / 'Brno-město' by base city prefix when matching candidates."""
    norm = normalize_search_text(city)
    return norm.split("-")[0].split()[0] if norm else ""


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def _index_schools(schools: list[School]):
    by_city_base: dict[str, list[tuple[School, str, str, str]]] = defaultdict(list)
    for s in schools:
        base = _city_base(s.city)
        by_city_base[base].append(
            (s, normalize_search_text(s.full_name), normalize_search_text(s.label), _core_name(s.label))
        )
    return by_city_base


def find_candidate_schools(city: str, name: str, schools_by_city=None, limit: int = 5) -> list[dict]:
    """Return top matching existing School rows for a manual entry."""
    if schools_by_city is None:
        schools_by_city = _index_schools(list(School.objects.all()))
    base = _city_base(city)
    name_norm = normalize_search_text(name)
    name_core = _core_name(name)
    scored = []
    for s, s_full_norm, s_label_norm, s_core in schools_by_city.get(base, []):
        ratio = max(
            _similarity(name_norm, s_full_norm),
            _similarity(name_norm, s_label_norm),
            _similarity(name_core, s_core) if name_core and s_core else 0.0,
        )
        if name_core and s_core and (name_core in s_core or s_core in name_core):
            ratio = max(ratio, 0.85)
        if ratio >= 0.62:
            scored.append((ratio, s))
    scored.sort(key=lambda x: (-x[0], x[1].full_name))
    return [{"school": s, "score": int(round(r * 100))} for r, s in scored[:limit]]


def _manual_participants_qs():
    return (
        Participant.objects.filter(school__isnull=True)
        .exclude(school_alt_name__isnull=True)
        .exclude(school_alt_name="")
        .select_related("user")
    )


def get_pending_school_groups(schools: list[School] | None = None, include_matches: bool = True) -> list[dict]:
    """Group manual Participant school_alt_* entries by normalized (city, name)."""
    schools_by_city = _index_schools(schools if schools is not None else list(School.objects.all())) if include_matches else None
    groups: dict[tuple[str, str], dict] = {}
    for p in _manual_participants_qs().iterator(chunk_size=500):
        raw_name = (p.school_alt_name or "").strip()
        if not raw_name:
            continue
        raw_city = (p.school_alt_city or "").strip()
        key = _norm_key(raw_city, raw_name)
        g = groups.get(key)
        if g is None:
            g = {
                "norm_city": key[0],
                "norm_name": key[1],
                "name": raw_name,
                "city": raw_city,
                "street": (p.school_alt_street or "").strip(),
                "zip_code": (p.school_alt_zip_code or "").strip(),
                "country": p.country if p.country in ("cz", "sk") else "cz",
                "category": infer_school_category("", raw_name),
                "participants": [],
                "count": 0,
            }
            groups[key] = g
        else:
            if not g["street"] and p.school_alt_street:
                g["street"] = p.school_alt_street.strip()
            if not g["zip_code"] and p.school_alt_zip_code:
                g["zip_code"] = p.school_alt_zip_code.strip()
        g["participants"].append(p)
        g["count"] += 1

    result = list(groups.values())
    for g in result:
        if include_matches:
            g["matches"] = find_candidate_schools(g["city"], g["name"], schools_by_city, limit=3)
            g["best_match"] = g["matches"][0] if g["matches"] else None
        else:
            g["matches"] = []
            g["best_match"] = None

    result.sort(key=lambda g: (-g["count"], g["city"].lower(), g["name"].lower()))
    return result


def _make_cluster_key(kind: str, tokens: list[str]) -> str:
    raw = f"{kind}:" + "|".join(sorted(tokens))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def get_matching_participants_multi(pairs: list[tuple[str, str]]) -> list[dict]:
    """Load manual Participant rows grouped per normalized (city, name) pair."""
    wanted = {
        (normalize_search_text(c), normalize_search_text(n))
        for c, n in pairs
        if normalize_search_text(n)
    }
    if not wanted:
        return []
    buckets: dict[tuple[str, str], list[Participant]] = defaultdict(list)
    qs = _manual_participants_qs().order_by("user__last_name", "user__first_name", "user__email")
    for p in qs:
        raw_name = (p.school_alt_name or "").strip()
        if not raw_name:
            continue
        key = _norm_key(p.school_alt_city or "", raw_name)
        if key in wanted:
            buckets[key].append(p)
    groups = []
    for key, participants in buckets.items():
        if not participants:
            continue
        first = participants[0]
        groups.append(
            {
                "key": encode_variant_item(key[0], key[1]),
                "norm_city": key[0],
                "norm_name": key[1],
                "name": (first.school_alt_name or "").strip(),
                "city": (first.school_alt_city or "").strip(),
                "street": next((p.school_alt_street.strip() for p in participants if p.school_alt_street), ""),
                "zip_code": next((p.school_alt_zip_code.strip() for p in participants if p.school_alt_zip_code), ""),
                "country": first.country if first.country in ("cz", "sk") else "cz",
                "participants": participants,
                "count": len(participants),
            }
        )
    groups.sort(key=lambda g: (-g["count"], g["city"].lower(), g["name"].lower()))
    return groups


def get_similar_school_groups(
    schools: list[School] | None = None,
    pending_groups: list[dict] | None = None,
) -> list[dict]:
    """Find duplicate/similar DB school clusters (shared code or similar name in same city)."""
    if schools is None:
        schools = list(School.objects.all())
    ignored_keys = set(IgnoredSchoolDuplicate.objects.values_list("pair_key", flat=True))

    clusters = []
    seen_sets: set[frozenset[str]] = set()

    # 1. Existing DB schools sharing the same external_id.
    by_ext: dict[str, list[School]] = defaultdict(list)
    for s in schools:
        if s.external_id:
            by_ext[s.external_id].append(s)
    for ext_id, items in sorted(by_ext.items()):
        if len(items) > 1:
            ids = frozenset(str(s.pk) for s in items)
            seen_sets.add(ids)
            ckey = _make_cluster_key("db", list(ids))
            if ckey in ignored_keys:
                continue
            clusters.append(
                {
                    "cluster_key": ckey,
                    "label": f"Shodný kód {ext_id}: " + " / ".join(s.label for s in items[:3]),
                    "reason": f"Shodný kód ({ext_id})",
                    "schools": items,
                    "school_ids_param": ",".join(str(s.pk) for s in items),
                    "pending": [],
                    "pending_items": [],
                }
            )

    # 2. Existing DB schools in the same city base with very similar names (precompute norms once).
    by_city: dict[str, list[tuple[School, str, str]]] = defaultdict(list)
    for s in schools:
        by_city[_city_base(s.city)].append(
            (s, normalize_search_text(s.label), _core_name(s.label))
        )
    for _, city_entries in sorted(by_city.items()):
        if len(city_entries) < 2:
            continue
        used = set()
        for i, (s1, n1, c1) in enumerate(city_entries):
            if s1.pk in used:
                continue
            group = [s1]
            for s2, n2, c2 in city_entries[i + 1 :]:
                if s2.pk in used or s1.country != s2.country:
                    continue
                if _similarity(n1, n2) >= 0.86 or (
                    c1 and c2 and len(c1) >= 5 and _similarity(c1, c2) >= 0.88
                ):
                    group.append(s2)
                    used.add(s2.pk)
            if len(group) > 1:
                ids = frozenset(str(s.pk) for s in group)
                if ids not in seen_sets:
                    seen_sets.add(ids)
                    used.add(s1.pk)
                    ckey = _make_cluster_key("db", list(ids))
                    if ckey in ignored_keys:
                        continue
                    clusters.append(
                        {
                            "cluster_key": ckey,
                            "label": f"Podobný název ({s1.city}): " + " / ".join(s.label for s in group[:3]),
                            "reason": f"Podobný název ({s1.city})",
                            "schools": group,
                            "school_ids_param": ",".join(str(s.pk) for s in group),
                            "pending": [],
                            "pending_items": [],
                        }
                    )

    # 3. Similar pending user-entered schools in the same city base (precompute core names once).
    if pending_groups is None:
        pending_groups = get_pending_school_groups(schools, include_matches=False)
    pend_by_city: dict[str, list[tuple[dict, str]]] = defaultdict(list)
    for pg in pending_groups:
        pend_by_city[_city_base(pg["city"])].append((pg, _core_name(pg["name"])))
    for _, p_entries in sorted(pend_by_city.items()):
        if len(p_entries) < 2:
            continue
        used_idx = set()
        for i, (g1, c1) in enumerate(p_entries):
            if i in used_idx:
                continue
            cluster = [g1]
            for j in range(i + 1, len(p_entries)):
                if j in used_idx:
                    continue
                g2, c2 = p_entries[j]
                if _similarity(g1["norm_name"], g2["norm_name"]) >= 0.78 or (
                    c1 and c2 and len(c1) >= 4 and _similarity(c1, c2) >= 0.82
                ):
                    cluster.append(g2)
                    used_idx.add(j)
            if len(cluster) > 1:
                used_idx.add(i)
                tokens = [encode_variant_item(g["norm_city"], g["norm_name"]) for g in cluster]
                ckey = _make_cluster_key("pending", tokens)
                if ckey in ignored_keys:
                    continue
                clusters.append(
                    {
                        "cluster_key": ckey,
                        "label": f"Podobné ruční záznamy ({g1['city'] or 'bez obce'}): "
                        + " / ".join(g["name"] for g in cluster[:3]),
                        "reason": f"Podobné ruční záznamy ({g1['city'] or 'bez obce'})",
                        "schools": [],
                        "school_ids_param": "",
                        "pending": cluster,
                        "pending_items": tokens,
                    }
                )

    return clusters
