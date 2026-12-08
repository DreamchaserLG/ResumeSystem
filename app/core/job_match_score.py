"""Transparent score components for the reviewed evidence formula."""
import math
import re

from app.core.extraction import degree_value, norm

DUTY_KINDS = ("duty", "role")
SEMANTIC_KINDS = (*DUTY_KINDS, "qualification")
SCORE_VERSION = "evidence-v4-content-cap"
SEMANTIC_WEIGHT = .65
STRUCTURED_WEIGHT = .35
SKILL_PENALTY = .4
STRUCTURED_WEIGHTS = {"education": .25, "experience": .30, "skill": .45}
FAMILY_WEIGHTS = {"work": .35, "project": .30}
FAMILIES = {"work": "work", "internship": "work", "project": "project", "campus_project": "project"}
# Fixed evidence anchors, independent of the current candidate pool.
SEMANTIC_ANCHORS = ((.30, 0), (.50, .45), (.60, .76), (.70, .95), (.82, 1))
CONTENT_ANCHORS = ((0, 15), (30, 25), (80, 40), (150, 60), (260, 82), (420, 100))
CLAUSE_BOUNDARY = re.compile(r"[。！？；;，,\n]")
NEGATION = re.compile(r"(?:未(?:曾|能|有)?|没有|不(?:会|具备|熟悉|掌握|擅长|要求|需要)|无)"
                      r"[^。！？；;，,\n]{0,8}$|\b(?:no|not|without|never)\s+(?:\w+\s+){0,3}$", re.I)
DEGREE_TOKEN = r"(?:高中|大专|专科|本科|学士|硕士(?:研究生)?|博士(?:研究生)?)"
DEGREE_ALTERNATIVES = rf"{DEGREE_TOKEN}(?:\s*(?:或|/|／|、)\s*{DEGREE_TOKEN})*"
DEGREE_CRITERION = re.compile(
    rf"{DEGREE_ALTERNATIVES}\s*(?:及以上|或以上|以上|学历|学位|优先)"
    rf"|学历(?:要求)?\s*[：:]\s*{DEGREE_ALTERNATIVES}"
    r"|\b(?:bachelor(?:['’]s)?|master(?:['’]s)?|ph\.?d\.?|doctorate|associate)\s*(?:degree|required|preferred)", re.I)
EXPERIENCE_CRITERION = re.compile(
    r"(?:(?:至少|不低于)\s*(?P<lower>\d{1,2})\s*年|(?<!\d)(?P<years>\d{1,2})\s*年(?:及)?以上)"
)


def education_criterion(requirements, levels):
    criteria = []
    for clause in CLAUSE_BOUNDARY.split(requirements):
        for hit in DEGREE_CRITERION.finditer(clause):
            if NEGATION.search(norm(clause[:hit.start()]).rstrip("：: ")):
                continue
            phrase = hit.group()
            levels_found = (degree_value(value) for value in re.findall(DEGREE_TOKEN, phrase) or [phrase])
            criteria.extend((levels.index(level), phrase) for level in levels_found if level in levels)
    return min(criteria, default=None)


def experience_criterion(requirements):
    for clause in CLAUSE_BOUNDARY.split(requirements):
        hit = EXPERIENCE_CRITERION.search(clause)
        if hit and re.search("经验|经历|从业", clause) and not NEGATION.search(norm(clause[:hit.start()])):
            years = int(hit["lower"] or hit["years"])
            if 0 < years <= 50:
                return years * 12, clause.strip()
    return None


def semantic_evidence(cosine):
    if cosine is None or not math.isfinite(cosine):
        return 0.0
    return min(1.0, max(0.0, cosine))


def semantic_support(cosine):
    value = semantic_evidence(cosine)
    if value <= SEMANTIC_ANCHORS[0][0]:
        return 0.0
    for (left, low), (right, high) in zip(SEMANTIC_ANCHORS, SEMANTIC_ANCHORS[1:]):
        if value <= right:
            return low + (high - low) * (value - left) / (right - left)
    return 1.0


def semantic_breakdown(requirements, type_scores):
    evidence = {}
    weights = {}
    family_totals = {}
    family_weights = {}
    for item in requirements:
        if item["kind"] not in SEMANTIC_KINDS:
            continue
        number, weight = item["requirement_no"], item["weight"]
        strengths = {}
        for kind, cosine in type_scores.get(number, {}).items():
            family = FAMILIES.get(kind)
            if family:
                strengths[family] = max(strengths.get(family, 0), semantic_support(cosine))
        denominator = sum(FAMILY_WEIGHTS[family] for family in strengths)
        evidence[number] = (sum(FAMILY_WEIGHTS[family] * score for family, score in strengths.items()) / denominator
                            if denominator else 0)
        weights[number] = weight
        for family, score in strengths.items():
            family_totals[family] = family_totals.get(family, 0) + score * weight
            family_weights[family] = family_weights.get(family, 0) + weight
    total = sum(score * weights[number] for number, score in evidence.items()) / (sum(weights.values()) or 1)
    return total, evidence, {
        family: round(100 * score / family_weights[family], 2) for family, score in family_totals.items()
    }


def content_score_cap(experience_chars):
    for (start, low), (end, high) in zip(CONTENT_ANCHORS, CONTENT_ANCHORS[1:]):
        if experience_chars <= end:
            return round(low + (high - low) * (experience_chars - start) / (end - start), 2)
    return 100


def evidence_score(requirements, type_scores, skill_evidence, education_status, *,
                   degree_gap=None, work_months=None, experience_chars=None):
    semantic, _, families = semantic_breakdown(requirements, type_scores)
    skills = [item for item in requirements if item["kind"] == "skill"]
    missing = [item for item in skills if item["mandatory"] and not skill_evidence.get(item["requirement_no"])]
    required_weight = sum(item["weight"] for item in skills if item["mandatory"])
    base_hit = (sum(item["weight"] for item in skills if skill_evidence.get(item["requirement_no"]))
                / (sum(item["weight"] for item in skills) or 1))
    missing_ratio = sum(item["weight"] for item in missing) / (required_weight or 1)
    skill = base_hit * (1 - SKILL_PENALTY * missing_ratio)
    education = (1.0 if education_status in {"meets_requirement", "not_required"}
                 else .2 if degree_gap is not None and degree_gap >= 2 else .5)
    target_months = max((item["minimum"] for item in requirements if item["kind"] == "months"), default=None)
    experience = None
    if target_months is not None:
        experience = (.5 if work_months is None else
                      1 / (1 + math.exp(-.8 * ((work_months - target_months) / 12 + 1))))
    skill_status = "not_required"
    if skills:
        skill_status = "inferred" if any(item.get("inferred") for item in skills) else "scored"
    components = {"education": education, "experience": experience, "skill": skill if skills else None}
    weight_sum = sum(STRUCTURED_WEIGHTS[key] for key, value in components.items() if value is not None)
    weights = {key: STRUCTURED_WEIGHTS[key] / weight_sum if value is not None else 0
               for key, value in components.items()}
    structured = sum(weights[key] * value for key, value in components.items() if value is not None)
    base_total = round(100 * (SEMANTIC_WEIGHT * semantic + STRUCTURED_WEIGHT * structured), 2)
    content_cap = content_score_cap(experience_chars) if experience_chars is not None else 100
    return {
        "total": min(base_total, content_cap),
        "total_before_content_cap": base_total,
        "content_cap": content_cap,
        "content_experience_chars": experience_chars,
        "semantic": round(100 * semantic, 2),
        "structured": round(100 * structured, 2),
        "semantic_weight": SEMANTIC_WEIGHT,
        "structured_weight": STRUCTURED_WEIGHT,
        "semantic_by_family": families,
        "education": round(100 * education, 2),
        "education_status": education_status,
        "education_gap": degree_gap,
        "experience": round(100 * experience, 2) if experience is not None else None,
        "experience_status": "not_required" if target_months is None else "unverified" if work_months is None else "scored",
        "experience_months": work_months,
        "required_experience_months": target_months,
        "skill": round(100 * skill, 2) if skills else None,
        "skill_coverage": round(100 * base_hit, 2) if skills else None,
        "skill_status": skill_status,
        "structured_weights": weights,
        "skill_penalty": SKILL_PENALTY,
        "version": SCORE_VERSION,
        "basis": "two_stage_evidence",
        "duty": round(100 * semantic, 2),
        "duty_weight": SEMANTIC_WEIGHT,
        "education_weight": STRUCTURED_WEIGHT * weights["education"],
        "skill_weight": STRUCTURED_WEIGHT * weights["skill"],
        "missing_required_skills": [item["original_text"] for item in missing],
    }


def skill_pattern(terms):
    variants = []
    for term in sorted({norm(term) for term in terms if norm(term)}, key=lambda value: (-len(value), value)):
        phrase = re.escape(term)
        if term[0].isascii() and term[0].isalnum():
            phrase = r"(?<![a-z0-9_])" + phrase
        if term[-1].isascii() and (term[-1].isalnum() or term[-1] in "+#"):
            phrase += r"(?![a-z0-9_+#])"
        variants.append(phrase)
    return re.compile("|".join(variants)) if variants else None


def verified_mention(pattern, document):
    if pattern is None:
        return None
    # Keep clause boundaries for negation checks before normalizing individual clauses.
    for clause in CLAUSE_BOUNDARY.split(document):
        line = norm(clause)
        for hit in pattern.finditer(line):
            before, after = line[:hit.start()].rstrip("：: "), line[hit.end():].lstrip()
            if not NEGATION.search(before) and not re.match(r"(?:经验)?\s*(?:暂无|缺失|待学习)|[:：]\s*无", after):
                return hit.group()
    return None
