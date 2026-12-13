"""The direction prompt and its one repair turn share these field limits."""

import re

from . import ui_actions, ui_improve

CONCEPTS = 2


def concept_limits(count: int) -> dict[str, int]:
    # Each layout and the held design cover all selected screens in one string.
    return {"purpose": 300, "hold": 600 * count, "label": ui_improve.LABEL, "name": 60,
            "line": 600, "pc": 800 * count, "phone": 800 * count, "take": 300,
            "interaction_archetype": 200, "analogy_domain": 120, "structural_transfer": 400}


def concept_shape(value, names: list[str], actions: list[dict] | None = None, *, depth: str = "") -> dict:
    """Two directions with optional references and, for deeper changes, distinct sources of inspiration."""

    if not isinstance(value, dict):
        raise ValueError("`ui-concepts` 는 객체다")
    limits = concept_limits(len(names))
    errors = []

    # The single repair turn is instructed to change only the fields named here.
    def text(raw, field: str, prefix: str = "") -> str:
        limit = limits[field]
        if isinstance(raw, str) and len(raw) > limit:
            errors.append(f"`{prefix}{field}` 는 {len(raw)}자다 ({limit}자 이하로 줄여라)")
        elif isinstance(raw, str) and (field == "hold" or raw.strip()):
            return raw.strip()
        else:
            required = "글" if field == "hold" else "비지 않은 글"
            errors.append(f"`{prefix}{field}` 는 {limit}자 이하의 {required}이어야 한다")
        return ""

    purposes = value.get("purposes")
    if not isinstance(purposes, list):
        purposes = []
    said = {p["screen"]: p.get("purpose") for p in purposes
            if isinstance(p, dict) and isinstance(p.get("screen"), str)}
    if len(purposes) != len(names) or set(said) != set(names):
        errors.append("`purposes` 는 고른 화면 " + ", ".join(names) + " 마다 하나씩이다")
    purposes = [{"screen": s, "purpose": text(said.get(s), "purpose", f"{s}.")} for s in names]
    hold = text(value.get("hold", ""), "hold")
    label = text(value.get("label"), "label")
    concepts = value.get("concepts")
    if not isinstance(concepts, list) or len(concepts) != CONCEPTS or not all(isinstance(c, dict) for c in concepts):
        errors.append(f"`concepts` 는 {CONCEPTS}개다")
        concepts = []
    out = []
    deep = depth in ("recompose", "fresh")
    for n, c in enumerate(concepts, 1):
        refs = c.get("references")
        if not isinstance(refs, list) or len(refs) > 2:
            errors.append(f"{n}번째 컨셉의 `references` 는 http(s) 원본 주소 0~2개의 배열이다")
            refs = []
        concept = {key: text(c.get(key), key, f"{n}.") for key in ("name", "label", "line", "pc", "phone")}
        concept["references"] = []
        for key in ("interaction_archetype", "analogy_domain", "structural_transfer"):
            if deep or key in c:
                concept[key] = text(c.get(key), key, f"{n}.")
        for i, ref in enumerate(refs, 1):
            prefix = f"{n}.references.{i}."
            url = ref.get("url") if isinstance(ref, dict) else None
            if not isinstance(url, str) or not re.fullmatch(r"https?://\S+", url):
                errors.append(f"`{prefix}url` 은 http(s) 원본 주소다")
            take = ref.get("take") if isinstance(ref, dict) else None
            concept["references"].append({"url": url, "take": text(take, "take", prefix)})
        out.append(concept)
    if len({c["name"] for c in out}) != len(out):
        errors.append("두 컨셉은 서로 다른 이름의 다른 구성이다")
    if deep and len({" ".join(c["analogy_domain"].lower().split()) for c in out}) != len(out):
        errors.append("두 컨셉의 analogy_domain 은 서로 다른 영역이어야 한다")
    result = {"purposes": purposes, "hold": hold, "label": label, "concepts": out}
    if actions is not None:
        try:
            result["marks"] = ui_actions.marks_shape(value.get("marks", {}), actions)
        except ValueError as exc:
            errors.append(str(exc))
    if errors:
        raise ValueError("\n".join(errors))
    return result
